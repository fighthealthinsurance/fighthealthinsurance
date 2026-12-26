"""Prod's object-store client carries its own request limits.

Requests to the object store are bounded by the HTTP client's timeouts
(Prod.minio_http_client), not by interrupting the calling thread, so a store
that takes the connection and goes quiet costs seconds rather than minio-py's
default of minutes per try.
"""

import socket
import threading
import time

import pytest

from fighthealthinsurance import settings as fhi_settings


def _prod(**overrides):
    cfg = fhi_settings.Prod()
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def test_http_client_uses_the_configured_timeouts():
    client = _prod(
        MINIO_CONNECT_TIMEOUT_S=1.5, MINIO_READ_TIMEOUT_S=7.0
    ).minio_http_client()
    timeout = client.connection_pool_kw["timeout"]
    assert (timeout.connect_timeout, timeout.read_timeout) == (1.5, 7.0)


def test_http_client_retries_a_bounded_number_of_times():
    client = _prod(MINIO_RETRIES=1).minio_http_client()
    assert client.connection_pool_kw["retries"].total == 1


def test_http_client_ignores_retry_after():
    # A 503's Retry-After would otherwise set the sleep between retries.
    client = _prod().minio_http_client()
    assert client.connection_pool_kw["retries"].respect_retry_after_header is False


@pytest.fixture
def silent_server():
    """A local port that accepts connections and never sends a byte."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    held = []
    stop = threading.Event()

    def accept():
        server.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
                held.append(conn)
            except OSError:
                continue

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    yield f"127.0.0.1:{server.getsockname()[1]}"
    stop.set()
    thread.join(timeout=2)
    for conn in held:
        conn.close()
    server.close()


def test_store_that_never_answers_is_given_up_on_quickly(silent_server):
    cfg = _prod(
        MINIO_STORAGE_ENDPOINT=silent_server,
        MINIO_STORAGE_ACCESS_KEY="test-access",
        MINIO_STORAGE_SECRET_KEY="test-secret",
        MINIO_STORAGE_MEDIA_BUCKET_NAME="test-bucket",
        MINIO_STORAGE_REGION="us-east-1",
        MINIO_CONNECT_TIMEOUT_S=0.3,
        MINIO_READ_TIMEOUT_S=0.3,
        MINIO_RETRIES=0,
    )
    start = time.monotonic()
    storage = cfg.EXTERNAL_STORAGE_B
    elapsed = time.monotonic() - start
    assert (storage, elapsed < 10) == (None, True)


def test_http_client_retries_the_posts_of_a_multipart_upload():
    retries = _prod().minio_http_client().connection_pool_kw["retries"]
    assert retries.is_retry("POST", 503)


@pytest.fixture
def slow_server():
    """A local port that takes a request body slowly but never stops, then
    answers 200. Yields its address and the bodies' sizes as received."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Small, so the sender waits on the reader as it would over a slow link.
    server.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32 * 1024)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    sizes = []

    def serve(conn):
        with conn:
            try:
                head = b""
                while b"\r\n\r\n" not in head:
                    head += conn.recv(4096)
                head, _, body = head.partition(b"\r\n\r\n")
                length = int(head.lower().split(b"content-length: ")[1].split()[0])
                got = len(body)
                while got < length:
                    chunk = conn.recv(32 * 1024)
                    if not chunk:
                        return
                    got += len(chunk)
                    time.sleep(0.02)
                sizes.append(got)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass

    def accept():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(conn,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    yield f"127.0.0.1:{server.getsockname()[1]}", sizes
    server.close()


def test_an_upload_slower_than_the_connect_limit_is_not_cut_off(slow_server):
    address, sizes = slow_server
    client = _prod(
        MINIO_CONNECT_TIMEOUT_S=0.5, MINIO_READ_TIMEOUT_S=10.0, MINIO_RETRIES=0
    ).minio_http_client()
    # Loopback would otherwise buffer the whole body and hide the wait.
    client.connection_pool_kw["socket_options"] = [
        (socket.SOL_SOCKET, socket.SO_SNDBUF, 32 * 1024)
    ]
    body = b"x" * (3 * 1024 * 1024)
    start = time.monotonic()
    response = client.request("PUT", f"http://{address}/file", body=body)
    took = time.monotonic() - start
    assert (response.status, sizes) == (200, [len(body)])
    assert took > 1.0, "the server was too quick for this to show anything"


def test_a_store_down_at_startup_is_tried_again_later():
    cfg = _prod(
        MINIO_STORAGE_ENDPOINT="store.example",
        MINIO_STORAGE_ACCESS_KEY="test-access",
        MINIO_STORAGE_SECRET_KEY="test-secret",
        MINIO_STORAGE_MEDIA_BUCKET_NAME="test-bucket",
        EXTERNAL_STORAGE_B=None,
    )
    assert cfg.COMBINED_STORAGE._connect == cfg.connect_object_store


def test_a_store_that_is_not_configured_is_never_tried():
    cfg = _prod(MINIO_STORAGE_ENDPOINT=None, EXTERNAL_STORAGE_B=None)
    assert cfg.COMBINED_STORAGE._connect is None
