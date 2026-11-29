"""Sentry events and traces leave out the visitor's address headers.

With send_default_pii off, sentry-sdk leaves out X-Forwarded-For and
X-Real-IP, but not CF-Connecting-IP, which every request carries, nor the
other address and location headers. before_send_filter and
before_send_transaction_filter drop them (sentry_filters.CLIENT_ADDRESS_HEADERS),
whatever their case, and keep the rest of the request's headers.
"""

import sentry_sdk
from sentry_sdk.transport import Transport

from fighthealthinsurance.sentry_filters import (
    CLIENT_ADDRESS_HEADERS,
    before_send_filter,
    before_send_transaction_filter,
    strip_client_address_headers,
)

# Documentation addresses and made-up places only.
ADDRESS_HEADERS = {
    "CF-Connecting-IP": "203.0.113.7",
    "Cf-Connecting-Ipv6": "2001:db8::7",
    "cf-pseudo-ipv4": "240.0.0.7",
    "True-Client-Ip": "203.0.113.8",
    "X-Forwarded-For": "203.0.113.9, 198.51.100.2",
    "X-Original-Forwarded-For": "203.0.113.10",
    "x-real-ip": "203.0.113.11",
    "X-CLIENT-IP": "203.0.113.12",
    "X-Cluster-Client-Ip": "203.0.113.13",
    "Forwarded": "for=203.0.113.14;proto=https",
    "CF-IPCountry": "ZZ",
    "Cf-Ipcity": "Exampleville",
    "cf-ipcontinent": "XX",
    "CF-IPLatitude": "12.3456",
    "cf-iplongitude": "-65.4321",
    "Cf-Region": "Example Region",
    "CF-Region-Code": "EX",
    "cf-metro-code": "999",
    "Cf-Postal-Code": "00000",
    "CF-Timezone": "Etc/GMT+12",
}
OTHER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (test)",
    "Accept": "text/html",
    "Accept-Language": "en-US",
    "Host": "www.fighthealthinsurance.com",
}


def _request(headers=None):
    return {
        "url": "https://www.fighthealthinsurance.com/appeal/",
        "method": "GET",
        "headers": dict(headers if headers is not None else ADDRESS_HEADERS)
        | OTHER_HEADERS,
    }


def _left(headers) -> list:
    return [name for name in headers if str(name).lower() in CLIENT_ADDRESS_HEADERS]


class TestTheHeaderList:
    def test_every_header_of_the_test_is_on_it_in_lower_case(self):
        assert {name.lower() for name in ADDRESS_HEADERS} == set(CLIENT_ADDRESS_HEADERS)


class TestStripClientAddressHeaders:
    def test_address_headers_go_whatever_their_case_and_the_rest_stay(self):
        event = {"request": _request()}
        strip_client_address_headers(event)
        assert event["request"]["headers"] == OTHER_HEADERS

    def test_underscored_names_go_too(self):
        event = {"request": _request({"CF_CONNECTING_IP": "203.0.113.7"})}
        strip_client_address_headers(event)
        assert event["request"]["headers"] == OTHER_HEADERS

    def test_a_list_of_pairs_loses_them_too(self):
        pairs = [[name, value] for name, value in ADDRESS_HEADERS.items()]
        pairs += [[name, value] for name, value in OTHER_HEADERS.items()]
        event = {"request": {"headers": pairs}}
        strip_client_address_headers(event)
        assert event["request"]["headers"] == [
            [name, value] for name, value in OTHER_HEADERS.items()
        ]

    def test_shapes_it_cannot_read_are_left_as_they_are(self):
        for event in (
            None,
            "text",
            {},
            {"request": None},
            {"request": "text"},
            {"request": {"headers": None}},
            {"request": {"headers": "CF-Connecting-IP: 203.0.113.7"}},
            {"request": {"headers": [None, [], ["CF-Connecting-IP"]]}},
        ):
            assert strip_client_address_headers(event) is event


class TestBothFiltersStripThem:
    def test_an_error_event(self):
        event = before_send_filter(
            {"message": "a real error", "request": _request()}, {}
        )
        assert event["request"]["headers"] == OTHER_HEADERS

    def test_a_routed_transaction(self):
        event = before_send_transaction_filter(
            {
                "type": "transaction",
                "transaction": "/appeal/",
                "transaction_info": {"source": "route"},
                "request": _request(),
            },
            {},
        )
        assert event["request"]["headers"] == OTHER_HEADERS

    def test_a_delete_confirmation_transaction(self):
        request = _request()
        request["url"] = "https://www.fighthealthinsurance.com/confirm-delete"
        event = before_send_transaction_filter(
            {
                "type": "transaction",
                "transaction": "/confirm-delete",
                "transaction_info": {"source": "route"},
                "request": request,
            },
            {},
        )
        assert _left(event["request"]["headers"]) == []


class _Capture(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.payloads: list = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            payload = item.payload.json
            if payload is not None:
                self.payloads.append(payload)


class TestARealClientSendsNone:
    """An event and a transaction through a real client, its hooks set as in
    asgi.py, the request headers added the way an integration adds them. No
    integrations: setting one up changes the process for every later test."""

    def test_neither_an_event_nor_a_transaction_carries_them(self):
        transport = _Capture()
        client = sentry_sdk.Client(
            dsn="https://key@sentry.invalid/1",
            transport=transport,
            traces_sample_rate=1.0,
            default_integrations=False,
            auto_enabling_integrations=False,
            before_send=before_send_filter,
            before_send_transaction=before_send_transaction_filter,
        )

        def add_request(event, hint):
            event["request"] = _request()
            return event

        try:
            with sentry_sdk.new_scope() as scope:
                scope.set_client(client)
                scope.add_event_processor(add_request)
                sentry_sdk.capture_message("a real error")
                with sentry_sdk.start_transaction(name="/appeal/", source="route"):
                    pass
            client.flush()
        finally:
            client.close()

        kinds = sorted(p.get("type", "event") for p in transport.payloads)
        assert kinds == ["event", "transaction"]
        for payload in transport.payloads:
            headers = payload["request"]["headers"]
            assert _left(headers) == []
            for name, value in OTHER_HEADERS.items():
                assert headers[name] == value
            sent = repr(payload)
            for value in ADDRESS_HEADERS.values():
                assert value not in sent
        assert not sentry_sdk.get_client().is_active()
