"""Tests for CMS coverage integration in MLCitationsHelper.

These verify that:
- The DB cache short-circuits the network call when fresh entries exist.
- Stale cache entries trigger a refetch.
- The Medicare-plan path reads/writes the medicare_citations field, while
  commercial plans use generic_citations.
- _generate_citations_for_denial appends CMS citations alongside ML
  citations and dedupes them.
"""

import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from django.utils import timezone

from fighthealthinsurance.cms_coverage_api import (
    NCD_CITATION_MARKER,
    matcher_stamp,
    CMSCoverageCitations,
)
from fighthealthinsurance.ml.ml_citations_helper import MLCitationsHelper
from fighthealthinsurance.models import Denial


class TestMLCitationsHelperCMSIntegration:
    @pytest.fixture(autouse=True)
    def setup(self):
        self.mock_denial = MagicMock(spec=Denial)
        self.mock_denial.pk = None  # _denial_is_medicare_plan short-circuits
        self.mock_denial.denial_id = 12345
        self.mock_denial.procedure = "MRI"
        self.mock_denial.diagnosis = "Headache"
        self.mock_denial.denial_text = "Test denial text"
        self.mock_denial.health_history = "Test history"
        self.mock_denial.plan_context = ""
        self.mock_denial.ml_citation_context = None
        self.mock_denial.candidate_ml_citation_context = None
        self.mock_denial.candidate_procedure = None
        self.mock_denial.candidate_diagnosis = None
        self.mock_denial.microsite_slug = None
        self.mock_denial.use_external = False

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_procedure_or_diagnosis(self):
        denial = MagicMock(spec=Denial)
        denial.pk = None
        denial.procedure = None
        denial.diagnosis = None
        result = await MLCitationsHelper.generate_cms_coverage_citations(denial=denial)
        assert result == []

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_uses_fresh_cache_when_available(
        self, mock_fetch, mock_cache_cls, log_capture
    ):
        # Simulate a fresh DB cache hit on the variant-specific timestamp
        cache_entry = MagicMock()
        cached = [
            f"Cached NCD A, {NCD_CITATION_MARKER}",
            f"Cached NCD B, {NCD_CITATION_MARKER}",
        ]
        cache_entry.generic_citations = cached
        cache_entry.medicare_citations = []
        cache_entry.generic_updated_at = timezone.now()
        cache_entry.generic_matcher_stamp = matcher_stamp(
            cache_entry.generic_updated_at
        )
        cache_entry.medicare_updated_at = None

        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=cache_entry)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock()

        with log_capture() as cap:
            result = await MLCitationsHelper.generate_cms_coverage_citations(
                denial=self.mock_denial
            )

        assert result == cached
        mock_fetch.assert_not_called()
        mock_cache_cls.objects.aupdate_or_create.assert_not_awaited()
        # The procedure and diagnosis are the patient's medical details and
        # stay out of the logs.
        logged = " ".join(r["message"] for r in cap.records).lower()
        assert "mri" not in logged
        assert "headache" not in logged

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_refetches_fresh_cache_from_the_older_matcher(
        self, mock_fetch, mock_cache_cls
    ):
        # Written before titles had to match closely: no "may apply"
        # wording, so it may name an unrelated policy and is looked up again.
        cache_entry = MagicMock()
        cache_entry.generic_citations = ["Old-matcher NCD citation"]
        cache_entry.medicare_citations = []
        cache_entry.generic_updated_at = timezone.now()
        cache_entry.medicare_updated_at = None

        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=cache_entry)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock(
            return_value=(cache_entry, False)
        )
        # A complete lookup that found nothing.
        mock_fetch.return_value = CMSCoverageCitations([], complete=True)

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == []
        mock_fetch.assert_awaited_once()
        # The empty answer is stored for this matcher, so the next denial
        # doesn't look it up again.
        kwargs = mock_cache_cls.objects.aupdate_or_create.await_args.kwargs
        assert kwargs["defaults"]["generic_citations"] == []
        assert kwargs["defaults"]["generic_updated_at"] is not None

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_uses_cached_empty_result_from_this_matcher(
        self, mock_fetch, mock_cache_cls
    ):
        cache_entry = MagicMock()
        cache_entry.generic_citations = []
        cache_entry.medicare_citations = []
        cache_entry.generic_updated_at = timezone.now()
        cache_entry.generic_matcher_stamp = matcher_stamp(
            cache_entry.generic_updated_at
        )
        cache_entry.medicare_updated_at = None

        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=cache_entry)
        mock_cache_cls.objects.filter.return_value = mock_qs

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == []
        mock_fetch.assert_not_called()

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_failed_lookup_is_not_stored(self, mock_fetch, mock_cache_cls):
        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=None)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock()
        mock_fetch.side_effect = RuntimeError("lookup broke")

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == []
        mock_cache_cls.objects.aupdate_or_create.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    async def test_partly_parsed_report_never_stores_an_empty_result(
        self, mock_cache_cls
    ):
        from fighthealthinsurance.cms_coverage_api import CMSCoverageClient

        # A valid unrelated record, and the relevant one with no document_id.
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "data": [
                {"document_id": 11, "title": "Acupuncture"},
                {"title": "MRI"},
            ]
        }
        client = CMSCoverageClient(base_url="http://test.invalid")
        client._client = MagicMock(is_closed=False, get=AsyncMock(return_value=response))

        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=None)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock()

        with patch(
            "fighthealthinsurance.cms_coverage_api.get_cms_coverage_client",
            return_value=client,
        ):
            # A fresh fetch, then a hit on the in-process report.
            for _ in range(2):
                result = await MLCitationsHelper.generate_cms_coverage_citations(
                    denial=self.mock_denial
                )
                assert result == []

        assert client._client.get.await_count == 1
        mock_cache_cls.objects.aupdate_or_create.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    async def test_a_partial_result_serves_the_request_but_is_not_stored(
        self, mock_cache_cls
    ):
        from fighthealthinsurance.cms_coverage_api import CMSCoverageClient

        # A matching record, and another with no document_id.
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "data": [
                {"document_id": 11, "title": "MRI"},
                {"title": "Headache"},
            ]
        }
        client = CMSCoverageClient(base_url="http://test.invalid")
        client._client = MagicMock(is_closed=False, get=AsyncMock(return_value=response))

        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=None)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock()

        with patch(
            "fighthealthinsurance.cms_coverage_api.get_cms_coverage_client",
            return_value=client,
        ):
            result = await MLCitationsHelper.generate_cms_coverage_citations(
                denial=self.mock_denial
            )

        assert len(result) == 1
        mock_cache_cls.objects.aupdate_or_create.assert_not_awaited()

    def test_previous_read_path_only_sees_citations_or_a_miss(self):
        # During a rolling deploy, pods still on the previous code read rows
        # the new code wrote. This is that code's read path, verbatim from
        # before the change, run over both row shapes the new code writes.
        from fighthealthinsurance.ml.ml_citations_helper import _CMS_CACHE_TTL

        def previous_read(cache_entry, cache_field, timestamp_field, max_results):
            cached = getattr(cache_entry, cache_field) or []
            variant_updated_at = getattr(cache_entry, timestamp_field, None)
            fresh = (
                variant_updated_at is not None
                and (timezone.now() - variant_updated_at) < _CMS_CACHE_TTL
            )
            if cached and fresh:
                return list(cached)[:max_results]
            return None  # a miss: it looks the citations up itself

        written = [f"CMS National Coverage Determination 20.1, {NCD_CITATION_MARKER}"]
        for rows_citations, expected in ((written, written), ([], None)):
            entry = MagicMock()
            entry.generic_citations = rows_citations
            entry.generic_updated_at = timezone.now()
            result = previous_read(
                entry, "generic_citations", "generic_updated_at", max_results=3
            )
            assert result == expected
            if result is not None:
                assert all(isinstance(c, str) for c in result)

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_does_not_store_empty_result_during_an_outage(
        self, mock_fetch, mock_cache_cls
    ):
        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=None)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock()
        # Searched a stale or invalid report: not a finished lookup.
        mock_fetch.return_value = CMSCoverageCitations([], complete=False)

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == []
        mock_cache_cls.objects.aupdate_or_create.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_refetches_when_cache_is_stale(self, mock_fetch, mock_cache_cls):
        cache_entry = MagicMock()
        cache_entry.pk = 7
        cache_entry.generic_citations = ["Stale citation"]
        cache_entry.medicare_citations = []
        cache_entry.generic_updated_at = timezone.now() - datetime.timedelta(days=60)
        cache_entry.medicare_updated_at = None

        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=cache_entry)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock(
            return_value=(cache_entry, False)
        )

        mock_fetch.return_value = CMSCoverageCitations(["Fresh citation"], complete=True)

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == ["Fresh citation"]
        mock_fetch.assert_awaited_once()
        mock_cache_cls.objects.aupdate_or_create.assert_awaited_once()
        kwargs = mock_cache_cls.objects.aupdate_or_create.await_args.kwargs
        assert kwargs["procedure"] == "mri"
        assert kwargs["diagnosis"] == "headache"
        assert "generic_citations" in kwargs["defaults"]
        assert "generic_updated_at" in kwargs["defaults"]

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_refetches_when_other_variant_is_fresh_but_ours_is_missing(
        self, mock_fetch, mock_cache_cls
    ):
        # Medicare side was just refreshed, but generic side has never been
        # populated. We're a non-Medicare denial, so we must refetch.
        cache_entry = MagicMock()
        cache_entry.pk = 9
        cache_entry.generic_citations = []
        cache_entry.medicare_citations = ["Some Medicare citation"]
        cache_entry.generic_updated_at = None
        cache_entry.medicare_updated_at = timezone.now()

        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=cache_entry)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock(
            return_value=(cache_entry, False)
        )
        mock_fetch.return_value = ["Fresh generic citation"]

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == ["Fresh generic citation"]
        mock_fetch.assert_awaited_once()

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_creates_cache_entry_when_none_exists(
        self, mock_fetch, mock_cache_cls
    ):
        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=None)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock(
            return_value=(MagicMock(), True)
        )

        mock_fetch.return_value = CMSCoverageCitations(["New citation"], complete=True)

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == ["New citation"]
        mock_cache_cls.objects.aupdate_or_create.assert_awaited_once()
        kwargs = mock_cache_cls.objects.aupdate_or_create.await_args.kwargs
        assert kwargs["procedure"] == "mri"
        assert kwargs["diagnosis"] == "headache"
        assert kwargs["defaults"]["generic_citations"] == ["New citation"]
        assert kwargs["defaults"].get("generic_updated_at") is not None

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_does_not_persist_when_fetch_returns_empty(
        self, mock_fetch, mock_cache_cls
    ):
        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=None)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock()
        mock_fetch.return_value = []

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == []
        mock_cache_cls.objects.aupdate_or_create.assert_not_awaited()

    @pytest.mark.asyncio
    @patch.object(
        MLCitationsHelper, "generate_cms_coverage_citations", new_callable=AsyncMock
    )
    @patch.object(
        MLCitationsHelper, "generate_specific_citations", new_callable=AsyncMock
    )
    @patch.object(
        MLCitationsHelper, "generate_generic_citations", new_callable=AsyncMock
    )
    @patch(
        "fighthealthinsurance.ml.ml_citations_helper.best_within_timelimit",
        new_callable=AsyncMock,
    )
    async def test_underscore_helper_appends_cms_citations(
        self, mock_best, mock_generic, mock_specific, mock_cms
    ):
        mock_best.return_value = ["ML citation 1"]
        mock_generic.return_value = ["ML citation 1"]
        mock_specific.return_value = ["ML citation 1"]
        mock_cms.return_value = ["CMS NCD 220.5"]

        result = await MLCitationsHelper._generate_citations_for_denial(
            denial=self.mock_denial, timeout=30
        )

        assert "ML citation 1" in result
        assert "CMS NCD 220.5" in result

    @pytest.mark.asyncio
    @patch.object(
        MLCitationsHelper, "generate_cms_coverage_citations", new_callable=AsyncMock
    )
    @patch.object(
        MLCitationsHelper, "generate_specific_citations", new_callable=AsyncMock
    )
    @patch.object(
        MLCitationsHelper, "generate_generic_citations", new_callable=AsyncMock
    )
    @patch(
        "fighthealthinsurance.ml.ml_citations_helper.best_within_timelimit",
        new_callable=AsyncMock,
    )
    async def test_underscore_helper_dedupes_overlap(
        self, mock_best, mock_generic, mock_specific, mock_cms
    ):
        shared = "Shared citation"
        mock_best.return_value = [shared]
        mock_generic.return_value = [shared]
        mock_specific.return_value = [shared]
        mock_cms.return_value = [shared, "Unique CMS citation"]

        result = await MLCitationsHelper._generate_citations_for_denial(
            denial=self.mock_denial, timeout=30
        )

        assert result.count(shared) == 1
        assert "Unique CMS citation" in result

    @pytest.mark.asyncio
    @patch.object(
        MLCitationsHelper, "generate_cms_coverage_citations", new_callable=AsyncMock
    )
    @patch.object(
        MLCitationsHelper, "generate_generic_citations", new_callable=AsyncMock
    )
    async def test_underscore_helper_short_circuits_with_cms_only(
        self, mock_generic, mock_cms
    ):
        # Denial has no text/history, so only generic ML path runs
        denial = MagicMock(spec=Denial)
        denial.pk = None
        denial.denial_id = 99
        denial.procedure = "MRI"
        denial.diagnosis = "Headache"
        denial.denial_text = ""
        denial.health_history = ""
        denial.ml_citation_context = None

        mock_generic.return_value = []
        mock_cms.return_value = ["CMS NCD only"]

        result = await MLCitationsHelper._generate_citations_for_denial(
            denial=denial, timeout=30
        )

        assert result == ["CMS NCD only"]


    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "stamp",
        [
            # Written before the column existed.
            "",
            # An older matcher's.
            "1:{ts}",
            # This matcher's stamp of an earlier write: a pod still on the
            # old release has since replaced the list and its timestamp.
            "stale",
        ],
    )
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_a_list_from_an_older_matcher_is_looked_up_again(
        self, mock_fetch, mock_cache_cls, stamp
    ):
        # Fresh, well-formed, and empty: the older matcher found nothing for
        # "MRI", which the current one does. Only the stamp says so.
        now = timezone.now()
        cache_entry = MagicMock()
        cache_entry.generic_citations = []
        cache_entry.generic_updated_at = now
        cache_entry.generic_matcher_stamp = (
            matcher_stamp(now - datetime.timedelta(hours=1))
            if stamp == "stale"
            else stamp.format(ts=matcher_stamp(now).split(":")[1])
        )

        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=cache_entry)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock(
            return_value=(cache_entry, False)
        )
        mock_fetch.return_value = CMSCoverageCitations(["New NCD"], complete=True)

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == ["New NCD"]
        defaults = mock_cache_cls.objects.aupdate_or_create.await_args.kwargs[
            "defaults"
        ]
        assert defaults["generic_citations"] == ["New NCD"]
        # Stamped for its own timestamp, and nothing said about the other
        # variant's list, which keeps whatever stamp it had.
        assert defaults["generic_matcher_stamp"] == matcher_stamp(
            defaults["generic_updated_at"]
        )
        assert not any(k.startswith("medicare") for k in defaults)

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_lcd_citations")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_a_denial_with_a_state_gets_its_lcds_after_the_ncds(
        self, mock_fetch, mock_lcd, mock_cache_cls
    ):
        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=None)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock(
            return_value=(MagicMock(), True)
        )
        mock_fetch.return_value = CMSCoverageCitations(["An NCD"], complete=True)
        mock_lcd.return_value = CMSCoverageCitations(["An LCD"], complete=True)
        self.mock_denial.your_state = "CA"
        self.mock_denial.state = "TX"

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == ["An NCD", "An LCD"]
        # your_state is the column of record.
        assert mock_lcd.await_args.kwargs["state"] == "CA"
        assert mock_lcd.await_args.kwargs["medicare_plan"] is False
        # LCDs depend on the state, so only the NCDs are stored.
        defaults = mock_cache_cls.objects.aupdate_or_create.await_args.kwargs[
            "defaults"
        ]
        assert defaults["generic_citations"] == ["An NCD"]

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_lcd_citations")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_the_mirror_state_column_is_used_when_your_state_is_blank(
        self, mock_fetch, mock_lcd, mock_cache_cls
    ):
        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=None)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock()
        mock_fetch.return_value = CMSCoverageCitations([], complete=False)
        mock_lcd.return_value = CMSCoverageCitations(["An LCD"], complete=True)
        self.mock_denial.your_state = "  "
        self.mock_denial.state = "TX"

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == ["An LCD"]
        assert mock_lcd.await_args.kwargs["state"] == "TX"

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_lcd_citations")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_without_a_state_no_lcds_are_looked_up(
        self, mock_fetch, mock_lcd, mock_cache_cls
    ):
        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=None)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock()
        mock_fetch.return_value = CMSCoverageCitations(["An NCD"], complete=False)
        self.mock_denial.your_state = None
        self.mock_denial.state = None

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == ["An NCD"]
        mock_lcd.assert_not_called()

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.CMSCoverageCache")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_lcd_citations")
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_cms_coverage_citations")
    async def test_a_failed_lcd_lookup_keeps_the_ncds(
        self, mock_fetch, mock_lcd, mock_cache_cls
    ):
        mock_qs = MagicMock()
        mock_qs.afirst = AsyncMock(return_value=None)
        mock_cache_cls.objects.filter.return_value = mock_qs
        mock_cache_cls.objects.aupdate_or_create = AsyncMock()
        mock_fetch.return_value = CMSCoverageCitations(["An NCD"], complete=False)
        mock_lcd.side_effect = RuntimeError("lookup broke")
        self.mock_denial.your_state = "CA"

        result = await MLCitationsHelper.generate_cms_coverage_citations(
            denial=self.mock_denial
        )

        assert result == ["An NCD"]


    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_lcd_citations")
    async def test_stored_citations_get_the_lcds_of_the_state_as_it_is_now(
        self, mock_lcd
    ):
        from fighthealthinsurance.cms_coverage_api import LCD_CITATION_PREFIX

        texas = f"{LCD_CITATION_PREFIX} for Texas"
        california = f"{LCD_CITATION_PREFIX} for California"
        mock_lcd.return_value = CMSCoverageCitations([california], complete=True)
        self.mock_denial.your_state = "CA"

        result = await MLCitationsHelper._with_current_lcds(
            self.mock_denial, ["A study", texas]
        )

        assert result == ["A study", california]
        assert mock_lcd.await_args.kwargs["state"] == "CA"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state_moved", [True, False])
    async def test_lcds_are_stored_only_where_the_state_is_still_the_runs(
        self, state_moved
    ):
        # The state test is in the update itself, so a change landing just
        # before the write cannot leave the old state's LCDs on the row.
        from fighthealthinsurance.cms_coverage_api import LCD_CITATION_PREFIX

        texas = f"{LCD_CITATION_PREFIX} for Texas"
        self.mock_denial.your_state = "TX"
        self.mock_denial.state = "TX"
        rows = MagicMock()
        rows.aupdate = AsyncMock(return_value=1)
        same_state = rows.filter.return_value
        same_state.aupdate = AsyncMock(return_value=0 if state_moved else 1)

        written, stored = await MLCitationsHelper._store_citations(
            rows, "ml_citation_context", ["A study", texas], self.mock_denial
        )

        rows.filter.assert_called_once_with(your_state="TX", state="TX")
        assert stored == 1
        if state_moved:
            assert written == ["A study"]
            rows.aupdate.assert_awaited_once_with(ml_citation_context=["A study"])
        else:
            assert written == ["A study", texas]
            rows.aupdate.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_list_without_lcds_is_stored_whatever_the_state(self):
        rows = MagicMock()
        rows.aupdate = AsyncMock(return_value=1)

        written, stored = await MLCitationsHelper._store_citations(
            rows, "ml_citation_context", ["A study"], self.mock_denial
        )

        assert (written, stored) == (["A study"], 1)
        rows.filter.assert_not_called()

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.ml.ml_citations_helper.get_lcd_citations")
    async def test_stored_citations_lose_their_lcds_when_there_is_no_state(
        self, mock_lcd
    ):
        from fighthealthinsurance.cms_coverage_api import LCD_CITATION_PREFIX

        self.mock_denial.your_state = None
        self.mock_denial.state = None

        result = await MLCitationsHelper._with_current_lcds(
            self.mock_denial, ["A study", f"{LCD_CITATION_PREFIX} for Texas"]
        )

        assert result == ["A study"]
        mock_lcd.assert_not_called()


def test_a_cached_retired_ncd_is_looked_up_again():
    from fighthealthinsurance.ml.ml_citations_helper import _cached_cms_citations

    current = f"NCD 20.31 Intensive Cardiac Rehabilitation {NCD_CITATION_MARKER}"
    retired = f"NCD 20.10 Cardiac Rehabilitation Programs - RETIRED {NCD_CITATION_MARKER}"
    assert _cached_cms_citations([current]) == [current]
    assert _cached_cms_citations([current, retired]) is None


def test_retired_in_the_quoted_text_does_not_make_the_ncd_retired():
    from fighthealthinsurance.ml.ml_citations_helper import _cached_cms_citations

    quoting = (
        f"NCD 20.31 Intensive Cardiac Rehabilitation {NCD_CITATION_MARKER}; "
        'Excerpt: "Replaces the retired section 20.10."'
    )
    assert _cached_cms_citations([quoting]) == [quoting]
