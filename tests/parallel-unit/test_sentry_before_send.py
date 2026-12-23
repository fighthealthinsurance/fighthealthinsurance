"""Sentry's before_send hooks decide what reaches production error tracking.

Two properties matter and neither is obvious from reading the filters:

1. They must never raise. sentry-sdk wraps ``before_send`` in
   ``capture_internal_exceptions()``, so an exception inside a filter does not
   surface anywhere -- it silently DISCARDS the event. A malformed payload
   would therefore stop real errors from reaching Sentry with no signal at all,
   which is why the shape tests below feed in the nulls and non-dicts that
   ``event.get("exception", {}).get("values", [])`` used to trip over.
2. ``before_send_transaction_filter`` must keep routed traffic. It drops
   unrouted-path transactions (the scanner-probe noise), and if its check ever
   over-matched it would silently disable tracing for the whole site.
"""

import json
import logging
from urllib.parse import quote

import pytest
from loguru import logger

from fighthealthinsurance.sentry_filters import (
    UNROUTED_TRANSACTION_SOURCE,
    before_send_filter,
    before_send_transaction_filter,
    exception_values,
    loguru_integration,
    strip_local_variables_near_assistant_text,
)


def _exc_event(exc_type: str, value: str) -> dict:
    return {"exception": {"values": [{"type": exc_type, "value": value}]}}


def _transaction(source, name="/appeal/"):
    return {
        "type": "transaction",
        "transaction": name,
        "transaction_info": {"source": source},
    }


class TestRayNoiseIsDropped:
    @pytest.mark.parametrize(
        "message",
        [
            "Logstream proxy failed to connect",
            "ray: Unrecoverable error in data channel, shutting down",
        ],
    )
    def test_ray_message_is_dropped(self, message):
        assert before_send_filter({"message": message}, {}) is None

    def test_ray_grpc_logstream_exception_is_dropped(self):
        event = _exc_event(
            "ConnectionError", "Logstream proxy failed to connect after 5 retries"
        )
        assert before_send_filter(event, {}) is None

    def test_ray_grpc_channel_exception_is_dropped(self):
        event = _exc_event(
            "RpcError", "grpc_status:5 ... Channel for client abc123 not found"
        )
        assert before_send_filter(event, {}) is None

    def test_grpc_status_alone_is_kept(self):
        """Both halves are required -- grpc_status:5 shows up elsewhere."""
        event = _exc_event("RpcError", "grpc_status:5 while calling the ML backend")
        assert before_send_filter(event, {}) is event


class TestInfrastructureTeardownNoiseIsDropped:
    """Two unhandled exceptions that only ever mean "something shut down".

    Neither is reachable from application code and neither is actionable, but
    both arrive as unhandled errors at High priority: the gRPC channel-state
    watcher racing Ray's teardown (PYTHON-DJANGO-00-MP) and uvloop refusing to
    close a loop that is still running while asyncio unwinds a SIGTERM
    (PYTHON-DJANGO-00-MR).
    """

    def test_grpc_channel_watcher_race_is_dropped(self):
        event = _exc_event(
            "ValueError", "Cannot monitor channel state: Channel closed!"
        )
        assert before_send_filter(event, {}) is None

    def test_a_crash_chained_with_the_grpc_watcher_race_is_kept(self):
        """A real exception raised while handling the watcher race is a root
        cause, not teardown noise (review)."""
        event = {
            "exception": {
                "values": [
                    {
                        "type": "ValueError",
                        "value": "Cannot monitor channel state: Channel closed!",
                    },
                    {"type": "KeyError", "value": "'denial_id'"},
                ]
            }
        }
        assert before_send_filter(event, {}) is event

    def test_the_loop_message_alone_is_kept(self):
        """Without a SystemExit it means code closed a running loop -- a bug,
        and possibly the tail of a crash whose root cause rides along."""
        event = _exc_event("RuntimeError", "Cannot close a running event loop")
        assert before_send_filter(event, {}) is event

    def test_a_crash_that_chains_into_the_loop_message_is_kept(self):
        event = {
            "exception": {
                "values": [
                    {"type": "KeyError", "value": "'denial_id'"},
                    {
                        "type": "RuntimeError",
                        "value": "Cannot close a running event loop",
                    },
                ]
            }
        }
        assert before_send_filter(event, {}) is event

    def test_the_shutdown_artifact_is_found_beside_its_chained_systemexit(self):
        event = {
            "exception": {
                "values": [
                    {"type": "SystemExit", "value": "15"},
                    {
                        "type": "RuntimeError",
                        "value": "Cannot close a running event loop",
                    },
                ]
            }
        }
        assert before_send_filter(event, {}) is None

    def test_the_production_shape_with_two_runtime_errors_is_dropped(self):
        """The event this filter exists for carried two RuntimeErrors beside
        its SystemExit: the runner raises more than one while unwinding."""
        event = {
            "exception": {
                "values": [
                    {"type": "SystemExit", "value": "15"},
                    {"type": "RuntimeError", "value": "Event loop stopped"},
                    {
                        "type": "RuntimeError",
                        "value": "Cannot close a running event loop",
                    },
                ]
            }
        }
        assert before_send_filter(event, {}) is None

    def test_a_crash_that_rides_into_the_shutdown_is_kept(self):
        """An application exception beside the shutdown pair is a root cause
        that must not be dropped with the teardown noise (review)."""
        event = {
            "exception": {
                "values": [
                    {"type": "KeyError", "value": "'denial_id'"},
                    {"type": "SystemExit", "value": "15"},
                    {
                        "type": "RuntimeError",
                        "value": "Cannot close a running event loop",
                    },
                ]
            }
        }
        assert before_send_filter(event, {}) is event

    def test_a_failed_exit_is_not_a_routine_shutdown(self):
        """SystemExit: 1 is a process failing, not being told to stop."""
        event = {
            "exception": {
                "values": [
                    {"type": "SystemExit", "value": "1"},
                    {
                        "type": "RuntimeError",
                        "value": "Cannot close a running event loop",
                    },
                ]
            }
        }
        assert before_send_filter(event, {}) is event

    def test_an_application_runtimeerror_in_the_shutdown_is_kept(self):
        """RuntimeError is admitted only for the runner's own teardown
        messages; an application one is a root cause (review)."""
        event = {
            "exception": {
                "values": [
                    {"type": "RuntimeError", "value": "fax queue is wedged"},
                    {"type": "SystemExit", "value": "15"},
                    {
                        "type": "RuntimeError",
                        "value": "Cannot close a running event loop",
                    },
                ]
            }
        }
        assert before_send_filter(event, {}) is event

    def test_an_unreadable_entry_in_the_shutdown_is_kept(self):
        """An entry scrubbed to a non-dict could be the real crash, so a
        chain that is not wholly readable is never dropped whole (review)."""
        event = {
            "exception": {
                "values": [
                    "[Filtered]",
                    {"type": "SystemExit", "value": "15"},
                    {
                        "type": "RuntimeError",
                        "value": "Cannot close a running event loop",
                    },
                ]
            }
        }
        assert before_send_filter(event, {}) is event

    def test_an_unreadable_entry_beside_the_grpc_watcher_race_is_kept(self):
        event = {
            "exception": {
                "values": [
                    {
                        "type": "ValueError",
                        "value": "Cannot monitor channel state: Channel closed!",
                    },
                    "[Filtered]",
                ]
            }
        }
        assert before_send_filter(event, {}) is event

    def test_a_systemexit_alone_is_kept(self):
        """Only the teardown artifact is noise; an exit on its own is not."""
        event = _exc_event("SystemExit", "15")
        assert before_send_filter(event, {}) is event

    @pytest.mark.parametrize(
        "exc_type,value",
        [
            # Right text, wrong type: an application ValueError that happens to
            # quote the grpc message must still report.
            ("RuntimeError", "Cannot monitor channel state: Channel closed!"),
            ("ValueError", "Cannot close a running event loop"),
            # Right type, unrelated text.
            ("ValueError", "Cannot monitor the appeal queue depth"),
            ("RuntimeError", "Cannot close the fax connection"),
        ],
    )
    def test_near_misses_are_kept(self, exc_type, value):
        event = _exc_event(exc_type, value)
        assert before_send_filter(event, {}) is event


class TestUnroutedWebsocketIsDropped:
    """Channels raises ValueError for a websocket path matching no route; it
    escapes the ASGI app and uvicorn logs it at ERROR, so it becomes an event
    fingerprinted by the client-supplied path -- one new issue per probe."""

    def test_unrouted_websocket_exception_is_dropped(self):
        event = _exc_event("ValueError", "No route found for path 'ws/admin'.")
        assert before_send_filter(event, {}) is None

    def test_unrouted_websocket_log_message_is_dropped(self):
        event = {"message": "No route found for path 'ws/wp-login.php'."}
        assert before_send_filter(event, {}) is None

    def test_other_value_errors_are_kept(self):
        """Narrow on purpose: a ValueError from inside a consumer is a bug."""
        event = _exc_event("ValueError", "invalid literal for int() with base 10")
        assert before_send_filter(event, {}) is event

    def test_matching_text_under_another_type_is_kept(self):
        event = _exc_event("RuntimeError", "No route found for path 'ws/x'.")
        assert before_send_filter(event, {}) is event


class TestOrdinaryErrorsAreKept:
    def test_application_exception_is_kept(self):
        event = _exc_event("OperationalError", "could not connect to server")
        assert before_send_filter(event, {}) is event

    def test_message_only_event_is_kept(self):
        event = {"message": "appeal generation produced no text"}
        assert before_send_filter(event, {}) is event

    def test_empty_event_is_kept(self):
        event = {}
        assert before_send_filter(event, {}) is event


class TestMalformedPayloadsDoNotDropEvents:
    """A raise inside before_send is swallowed by sentry-sdk and the event is
    discarded, so every one of these must return the event, not blow up."""

    @pytest.mark.parametrize(
        "event",
        [
            {"exception": None},
            {"exception": {"values": None}},
            {"exception": {}},
            {"exception": {"values": []}},
            {"exception": {"values": [None]}},
            {"exception": {"values": ["[Filtered]"]}},
            {"exception": {"values": [{"type": None, "value": None}]}},
            {"message": None},
            # Containers that are truthy but the wrong type. Each of these
            # raised before the isinstance guards went in, and a raise inside
            # before_send discards the event.
            {"exception": "[Filtered]"},
            {"exception": {"values": "[Filtered]"}},
            {"exception": {"values": 42}},
            {"exception": {"values": [42]}},
            {"message": 42},
            {"message": ["not", "a", "string"]},
        ],
    )
    def test_malformed_event_is_kept(self, event):
        assert before_send_filter(event, {}) is event

    def test_non_dict_event_is_kept(self):
        """sentry types the hook against its own Event, but the annotation is
        Any precisely because we do not trust that; .get would raise."""
        event = "[Filtered]"
        assert before_send_filter(event, {}) is event

    @pytest.mark.parametrize(
        "message",
        [
            {"formatted": "Logstream proxy failed to connect"},
            {"message": "Unrecoverable error in data channel"},
        ],
    )
    def test_noise_in_a_dict_message_is_still_found(self, message):
        """sentry's Message interface allows a dict. `marker in {...}` tests
        KEYS, so the rule silently stopped matching -- as_text reads the
        rendered text ("formatted") or the template ("message") instead."""
        assert before_send_filter({"message": message}, {}) is None

    @pytest.mark.parametrize(
        "message",
        [
            # The marker is a PARAMETER of an unrelated failure.
            {
                "message": "Failed to process job %s",
                "params": ["Logstream proxy failed to connect"],
            },
            # The marker is only a dict KEY.
            {"Logstream proxy failed to connect": "irrelevant"},
            # The marker is in a sibling metadata field.
            {
                "formatted": "Payment declined for order 42",
                "debug_hint": "Unrecoverable error in data channel",
            },
            # ...or nested deeper in metadata.
            {
                "formatted": "DB timeout",
                "ctx": {"note": "grpc_status:5 Channel for client x"},
            },
        ],
    )
    def test_marker_in_metadata_does_not_drop_a_real_error(self, message):
        """The whole point of the filter is that real errors reach Sentry.

        Matching against str(the whole dict) would drop every one of these --
        an application failure whose parameter merely quotes a marker is not
        Ray noise. Matching stays narrow: rendered text only.
        """
        event = {"message": message}
        assert before_send_filter(event, {}) is event

    def test_message_whose_bool_raises_is_kept(self):
        """`not value` runs user-supplied __bool__/__len__ on a non-str. It
        sat outside as_text's try block, so a raise propagated and discarded
        the event."""

        class HostileBool:
            def __bool__(self):
                raise RuntimeError("__bool__ raised")

        event = {"message": HostileBool()}
        assert before_send_filter(event, {}) is event

    def test_message_whose_str_raises_is_kept(self):
        class HostileStr:
            def __str__(self):
                raise RuntimeError("__str__ raised")

        event = {"message": HostileStr()}
        assert before_send_filter(event, {}) is event

    def test_exception_value_whose_str_raises_is_kept(self):
        """The same coercion runs over exc["value"], not just the message."""

        class HostileStr:
            def __str__(self):
                raise RuntimeError("__str__ raised")

        event = {"exception": {"values": [{"type": "X", "value": HostileStr()}]}}
        assert before_send_filter(event, {}) is event

    def test_noise_is_still_found_beside_a_malformed_entry(self):
        event = {
            "exception": {
                "values": [
                    "[Filtered]",
                    {
                        "type": "ConnectionError",
                        "value": "Logstream proxy failed to connect",
                    },
                ]
            }
        }
        assert before_send_filter(event, {}) is None


class TestExceptionValues:
    def test_missing_key_yields_empty_list(self):
        assert exception_values({}) == []

    def test_null_exception_yields_empty_list(self):
        assert exception_values({"exception": None}) == []

    def test_null_values_yields_empty_list(self):
        assert exception_values({"exception": {"values": None}}) == []

    def test_non_dict_entries_are_dropped(self):
        event = {"exception": {"values": [None, "[Filtered]", {"type": "ValueError"}]}}
        assert exception_values(event) == [{"type": "ValueError"}]

    @pytest.mark.parametrize(
        "event",
        [
            {"exception": "[Filtered]"},
            {"exception": 42},
            {"exception": {"values": "[Filtered]"}},
            {"exception": {"values": 42}},
            "[Filtered]",
            None,
        ],
    )
    def test_malformed_container_yields_empty_list(self, event):
        """Every level is type-checked: a scrubbed or non-iterable container
        must read as 'no exceptions found', never raise."""
        assert exception_values(event) == []

    def test_tuple_values_are_accepted(self):
        """JSON has no tuples, but narrowing to `list` exactly would silently
        stop filtering if a payload ever arrives as one."""
        event = {"exception": {"values": ({"type": "ValueError"},)}}
        assert exception_values(event) == [{"type": "ValueError"}]


class TestTransactionFilter:
    def test_unrouted_transaction_is_dropped(self):
        event = _transaction(UNROUTED_TRANSACTION_SOURCE, name="/.env")
        assert before_send_transaction_filter(event, {}) is None

    @pytest.mark.parametrize("source", ["route", "view", "component", "custom", "task"])
    def test_routed_transaction_is_kept(self, source):
        """The guard against silently disabling tracing site-wide: anything
        that matched a route must survive."""
        event = _transaction(source)
        assert before_send_transaction_filter(event, {}) is event

    @pytest.mark.parametrize(
        "event",
        [
            {"type": "transaction", "transaction": "/appeal/"},
            {"type": "transaction", "transaction_info": None},
            {"type": "transaction", "transaction_info": {}},
            {},
        ],
    )
    def test_transaction_without_a_source_is_kept(self, event):
        assert before_send_transaction_filter(event, {}) is event

    @pytest.mark.parametrize(
        "event",
        [
            {"type": "transaction", "transaction_info": "[Filtered]"},
            {"type": "transaction", "transaction_info": 42},
            "[Filtered]",
            None,
        ],
    )
    def test_malformed_transaction_is_kept(self, event):
        """Dropping is the destructive outcome, so it needs a positive match
        on source -- never a failure to parse the payload."""
        assert before_send_transaction_filter(event, {}) is event

    def test_unrouted_source_constant_matches_sentry(self):
        """sentry-sdk labels the raw-path fallback TransactionSource.URL."""
        assert UNROUTED_TRANSACTION_SOURCE == "url"


def _framed_event(*modules: str, threads: bool = False) -> dict:
    """An error event whose stack passes through these modules, each frame
    holding a letter in its local variables."""
    frames = [
        {"module": module, "function": "f", "lineno": 1, "vars": {"letter": "MARKER"}}
        for module in modules
    ]
    holder = {"stacktrace": {"frames": frames}}
    if threads:
        return {"threads": {"values": [holder]}}
    return {
        "exception": {"values": [{"type": "DatabaseError", "value": "x", **holder}]}
    }


def _vars_left(event: dict) -> list:
    entries = (event.get("exception") or event.get("threads"))["values"]
    return [
        frame.get("vars")
        for entry in entries
        for frame in entry["stacktrace"]["frames"]
        if "vars" in frame
    ]


class TestLocalVariablesNearAnAssistantsLetter:
    """An error raised anywhere in a stack that passes through code holding
    an assistant's letter reaches Sentry without any frame's variables."""

    @pytest.mark.parametrize(
        "module",
        [
            "fighthealthinsurance.mcp_server",
            "fighthealthinsurance.assistant_handoff",
            "fighthealthinsurance.assistant_handoff_views",
            "mcp",
            "mcp.server.streamable_http",
        ],
    )
    def test_every_frame_loses_its_variables(self, module):
        event = _framed_event("django.db.backends.utils", module, "json.encoder")
        kept = before_send_filter(event, {})
        assert kept is event, "the event itself is kept"
        assert _vars_left(kept) == []
        frames = kept["exception"]["values"][0]["stacktrace"]["frames"]
        assert [f["function"] for f in frames] == ["f", "f", "f"]

    def test_a_thread_stack_loses_them_too(self):
        event = _framed_event("fighthealthinsurance.mcp_server", threads=True)
        assert _vars_left(before_send_filter(event, {})) == []

    @pytest.mark.parametrize(
        "module",
        [
            "fighthealthinsurance.views",
            "mcpx.client",
            "fighthealthinsurance.mcp_server_notes",
            "fighthealthinsurance.assistant_handoffs",
        ],
    )
    def test_other_stacks_keep_their_variables(self, module):
        event = _framed_event("django.core.handlers.base", module)
        assert len(_vars_left(before_send_filter(event, {}))) == 2

    @pytest.mark.parametrize(
        "event",
        [
            None,
            "scrubbed",
            {"exception": {"values": [{"stacktrace": None}]}},
            {"exception": {"values": [{"stacktrace": {"frames": "x"}}]}},
            {"exception": {"values": [{"stacktrace": {"frames": [None, 3]}}]}},
            {"threads": {"values": None}},
            {"exception": {"values": [{"stacktrace": {"frames": [{"module": 5}]}}]}},
        ],
    )
    def test_a_malformed_event_never_raises(self, event):
        assert strip_local_variables_near_assistant_text(event) is event


# What the delete confirmation link carries (views.send_delete_confirmation_email
# encodes it with quote). The "+" is the case parse_qs reads as a space.
CONFIRM_EMAIL = "Rebecca.Crumpler+fhi@example.com"
CONFIRM_TOKEN = "3f1c2b9e-1d7a-4c39-9a51-6f0e8d2c7b44"
CONFIRM_QUERY = f"token={CONFIRM_TOKEN}&email={quote(CONFIRM_EMAIL, safe='')}"
CONFIRM_URL = f"https://www.fighthealthinsurance.com/confirm-delete?{CONFIRM_QUERY}"


def _confirm_delete_values_left(event) -> list:
    """Each form of the email or token still anywhere in the event."""
    text = json.dumps(event).lower()
    forms = [CONFIRM_EMAIL, CONFIRM_TOKEN, quote(CONFIRM_EMAIL, safe="")]
    return [form for form in forms if form.lower() in text]


def _confirm_delete_transaction() -> dict:
    """A GET of the emailed link, shaped as sentry-sdk's ASGI and Django
    integrations send it (the query string unquoted, the URL without it)."""
    return {
        "type": "transaction",
        "transaction": "/confirm-delete",
        "transaction_info": {"source": "route"},
        "request": {
            "url": "https://www.fighthealthinsurance.com/confirm-delete",
            "method": "GET",
            "query_string": f"token={CONFIRM_TOKEN}&email={CONFIRM_EMAIL}",
            "headers": {"Host": "www.fighthealthinsurance.com"},
        },
        "contexts": {"trace": {"data": {"http.query": "?" + CONFIRM_QUERY}}},
        "spans": [{"op": "http.server", "description": f"GET {CONFIRM_URL}"}],
        "breadcrumbs": {
            "values": [{"category": "navigation", "data": {"to": CONFIRM_URL}}]
        },
    }


def _confirm_delete_error() -> dict:
    """An error raised by the confirming POST: the form body, the Referer
    (the link itself), and the view's local variables."""
    return {
        "transaction": "/confirm-delete",
        "exception": {
            "values": [
                {
                    "type": "RuntimeError",
                    "value": "db hiccup",
                    "stacktrace": {
                        "frames": [
                            {
                                "module": "fighthealthinsurance.views",
                                "vars": {
                                    "email": repr(CONFIRM_EMAIL.lower()),
                                    "token_str": repr(CONFIRM_TOKEN),
                                },
                            }
                        ]
                    },
                }
            ]
        },
        "request": {
            "url": "https://www.fighthealthinsurance.com/confirm-delete",
            "method": "POST",
            "headers": {"Referer": CONFIRM_URL},
            "data": {
                "csrfmiddlewaretoken": "csrf",
                "token": CONFIRM_TOKEN,
                "email": CONFIRM_EMAIL.lower(),
            },
        },
        "breadcrumbs": {
            "values": [{"message": f"confirming deletion for {CONFIRM_EMAIL}"}]
        },
    }


class TestDeleteConfirmationLinkStaysOutOfSentry:
    """The emailed link carries the person's email and deletion token."""

    def test_transaction_carries_neither_value(self):
        event = before_send_transaction_filter(_confirm_delete_transaction(), {})
        assert _confirm_delete_values_left(event) == []

    def test_transaction_is_still_sent(self):
        event = before_send_transaction_filter(_confirm_delete_transaction(), {})
        assert (event or {}).get("transaction") == "/confirm-delete"

    def test_error_event_carries_neither_value(self):
        event = before_send_filter(_confirm_delete_error(), {})
        assert _confirm_delete_values_left(event) == []

    def test_error_event_keeps_its_exception(self):
        event = before_send_filter(_confirm_delete_error(), {})
        assert "db hiccup" in json.dumps((event or {}).get("exception"))

    def _opened_from_the_link(self) -> dict:
        """The next page, opened from the confirmation page: same-origin, so
        the Referer is the whole link."""
        return {
            "type": "transaction",
            "transaction": "/about-us",
            "request": {
                "url": "https://www.fighthealthinsurance.com/about-us",
                "query_string": "utm_source=nav",
                "headers": {"Referer": CONFIRM_URL},
            },
        }

    def test_a_page_opened_from_the_link_carries_neither_value(self):
        for send in (before_send_transaction_filter, before_send_filter):
            event = send(self._opened_from_the_link(), {})
            assert event is not None
            assert _confirm_delete_values_left(event) == []

    def test_a_page_opened_from_the_link_scrubs_the_values_outside_the_referer(
        self,
    ):
        """The Referer's query is cut first, so a breadcrumb carrying the
        link shows the values are found and replaced everywhere else too."""
        event = self._opened_from_the_link()
        event["breadcrumbs"] = {
            "values": [{"category": "navigation", "data": {"from": CONFIRM_URL}}]
        }
        event = before_send_transaction_filter(event, {})
        assert _confirm_delete_values_left(event) == []

    def test_a_page_opened_from_the_link_keeps_its_own_query_string(self):
        event = before_send_transaction_filter(self._opened_from_the_link(), {})
        assert event["request"]["query_string"] == "utm_source=nav"

    def test_other_pages_keep_their_query_string(self):
        event = _transaction("route", name="/scan")
        event["request"] = {"url": "https://x/scan", "query_string": "email=a@b.com"}
        kept = before_send_transaction_filter(event, {})
        assert kept["request"].get("query_string") == "email=a@b.com"


def test_sentry_is_set_up_without_frame_local_variables():
    # asgi.py sets Sentry up at import, only in deployed environments, so read its call.
    import ast
    import pathlib

    import fighthealthinsurance

    source = (
        pathlib.Path(fighthealthinsurance.__file__).with_name("asgi.py").read_text()
    )
    calls = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "sentry_sdk.init"
    ]
    assert len(calls) == 1
    settings = {k.arg: k.value for k in calls[0].keywords}
    assert settings["include_local_variables"].value is False
    assert "loguru_integration()" in ast.unparse(settings["integrations"])


@pytest.mark.parametrize("which", ["event_format", "breadcrumb_format"])
def test_a_logged_error_reaches_sentry_without_variable_values(which):
    """Sentry's sinks are logging handlers added to loguru with these formats."""
    records = []

    class SentryHandler(logging.Handler):
        def emit(self, record):
            records.append(record)

    def send(patient_email):
        raise ConnectionError("mail server went away")

    # As Sentry adds it: the format read from the class, and loguru's own
    # backtrace and diagnose defaults.
    sink_format = getattr(type(loguru_integration()), which)
    sink = logger.add(SentryHandler(), format=sink_format)
    try:
        send("jane.doe@test-fhi.com")
    except ConnectionError:
        logger.opt(exception=True).error("Error sending the letter")
    finally:
        logger.remove(sink)

    (record,) = records
    assert record.getMessage().endswith(" - Error sending the letter")
    # The traceback still goes, in the field Sentry builds the exception from.
    assert record.exc_info[0] is ConnectionError
