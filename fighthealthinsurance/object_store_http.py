"""The object store's HTTP client: request limits that suit uploads.

urllib3 has no limit of its own for sending a request. While a body is sent
the socket still carries the *connect* timeout, and Python counts that
against one whole ``sendall``. minio-py hands over each part (up to 5 MiB) as
one bytes object, so a 5 second connect timeout failed every part that took
longer than 5 seconds to send, on every retry, however healthy the store.

The connections here send a body in small blocks. Each block gets the
timeout, so it bounds how long the store may stop taking bytes and not how
long the whole upload takes.
"""

from typing import Any, Iterator

import urllib3
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

#: The most bytes sent under one timeout.
SEND_BLOCK_BYTES = 64 * 1024

#: urllib3 leaves POST out by default. The store's POSTs start and finish a
#: multipart upload (any file over 5 MiB): starting one twice leaves an empty
#: upload behind, and finishing one twice fails the second time, which
#: CombinedStorage.save() answers by looking for the whole file.
RETRIED_METHODS = urllib3.Retry.DEFAULT_ALLOWED_METHODS | {"POST"}


def _blocks(data: Any) -> Iterator[Any]:
    if isinstance(data, (bytes, bytearray)) and len(data) > SEND_BLOCK_BYTES:
        view = memoryview(data)
        for start in range(0, len(view), SEND_BLOCK_BYTES):
            yield view[start : start + SEND_BLOCK_BYTES]
    else:
        yield data


class BlockHTTPConnection(HTTPConnection):
    def send(self, data: Any) -> None:
        for block in _blocks(data):
            super().send(block)


class BlockHTTPSConnection(HTTPSConnection):
    def send(self, data: Any) -> None:
        for block in _blocks(data):
            super().send(block)


class BlockHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = BlockHTTPConnection


class BlockHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = BlockHTTPSConnection


class ObjectStorePoolManager(urllib3.PoolManager):
    """A PoolManager whose connections send bodies in blocks."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.pool_classes_by_scheme = {
            "http": BlockHTTPConnectionPool,
            "https": BlockHTTPSConnectionPool,
        }
