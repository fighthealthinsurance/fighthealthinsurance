"""Tests in this folder run on several workers, in no fixed order.

A test that flushes the database takes the rows our migrations seed with it,
and every later test on that worker that reads them fails. Such tests belong in
tests/sync, which runs one at a time with the flushing tests last.
"""

import pytest
from django.test import TestCase, TransactionTestCase

FLUSHING_FIXTURES = {"transactional_db", "live_server", "django_db_reset_sequences"}


def flushes_the_database(item) -> bool:
    case = getattr(item, "cls", None)
    if case is not None and issubclass(case, TransactionTestCase):
        return not issubclass(case, TestCase)
    marker = item.get_closest_marker("django_db")
    # transaction is also the marker's first positional argument.
    if marker and (marker.kwargs.get("transaction") or any(marker.args[:1])):
        return True
    return not FLUSHING_FIXTURES.isdisjoint(getattr(item, "fixturenames", ()))


def test_nothing_here_flushes_the_database(request):
    here = request.path.parent
    flushing = sorted(
        {
            item.path.name
            for item in request.session.items
            if item.path.parent == here and flushes_the_database(item)
        }
    )
    assert flushing == [], "Move these to tests/sync, which runs one at a time"


class _Item:
    """As much of a pytest item as flushes_the_database reads."""

    def __init__(self, cls=None, marker=None, fixturenames=()):
        self.cls = cls
        self.marker = marker
        self.fixturenames = fixturenames

    def get_closest_marker(self, name):
        return self.marker


@pytest.mark.parametrize(
    "item, flushes",
    [
        (_Item(cls=TestCase), False),
        (_Item(cls=TransactionTestCase), True),
        (_Item(marker=pytest.mark.django_db.mark), False),
        (_Item(marker=pytest.mark.django_db(transaction=True).mark), True),
        (_Item(marker=pytest.mark.django_db(True).mark), True),
        (_Item(fixturenames=["db"]), False),
        (_Item(fixturenames=["live_server"]), True),
    ],
)
def test_a_flushing_test_is_recognised(item, flushes):
    assert flushes_the_database(item) is flushes
