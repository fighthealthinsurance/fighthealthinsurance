"""The autouse fixtures tests/sync uses (no live Temporal, no real OCR), and
one of its own: nothing here starts Ray."""

from unittest.mock import patch

import pytest

from tests.sync.conftest import _no_live_temporal, _ocr_reads_nothing  # noqa: F401


@pytest.fixture(autouse=True)
def _nothing_here_starts_ray():
    """Fail a test that would start Ray, rather than let it.

    The first ``.remote()`` or ``ray.get_actor`` in a process calls
    ``ray.init``, which with no cluster configured starts a local one. It
    outlives the test, and from then on ``ray_cluster_available()`` is true in
    this worker, so which later tests dispatch to a real actor depends on which
    ones xdist happens to send here. The failure is raised at teardown as well,
    because most callers log what a dispatch raises and carry on.
    """
    with patch(
        "ray.init", side_effect=RuntimeError("tests/parallel may not start Ray")
    ) as init:
        yield
    if init.called:
        pytest.fail(
            "This test tried to start Ray. Stub the actor ref it reaches, or "
            "move it to tests/sync, which runs one at a time."
        )
