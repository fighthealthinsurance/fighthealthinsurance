"""The same autouse fixtures as tests/sync: no live Temporal, no real OCR."""

from tests.sync.conftest import _no_live_temporal, _ocr_reads_nothing  # noqa: F401
