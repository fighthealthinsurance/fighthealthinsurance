"""The autouse fixtures tests/sync uses (no live Temporal, no real OCR), and
two of its own: each worker stores files in its own folders, and nothing here
starts Ray."""

from unittest.mock import patch

import pytest

from tests.sync.conftest import _no_live_temporal, _ocr_reads_nothing  # noqa: F401


@pytest.fixture(scope="session", autouse=True)
def _own_stored_file_folders(tmp_path_factory):
    """Keep uploads in this worker's own folders, not the ones under the
    repository that every worker would share."""
    from fighthealthinsurance.storage_health import stored_file_storage

    root = tmp_path_factory.mktemp("stored_files")
    with pytest.MonkeyPatch.context() as patched:
        for number, backend in enumerate(stored_file_storage().backends):
            patched.setattr(backend, "location", str(root / str(number)))
        yield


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
