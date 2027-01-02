"""Tests for the CMS Medicare Coverage Database client and citations helper.

These tests mock httpx so they exercise the full parsing/matching/framing
logic without hitting the real CMS API.
"""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from fighthealthinsurance.cms_coverage_api import (
    CMSCoverageClient,
    NCDDocument,
    _candidate_keywords,
    NCD_CITATION_MARKER,
    _filter_by_keyword,
    _meaningful_tokens,
    _singular,
    _parse_ncd_record,
    _tokenize,
    get_cms_coverage_citations,
)


def _make_response(status_code: int, json_payload: dict) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = json_payload
    response.text = ""
    return response


def _ncd_payload(records: list) -> dict:
    return {
        "meta": {
            "status": {"id": 200, "message": "OK"},
            "next_token": "",
        },
        "data": records,
    }


def _ncd_record(
    document_id: int = 220, display_id: str = "220.5", title: str = "MRI"
) -> dict:
    return {
        "document_id": document_id,
        "document_version": 1,
        "document_display_id": display_id,
        "last_updated": "01/01/2024",
        "document_type": "NCD",
        "title": title,
        "chapter": "220",
        "is_lab": 0,
        "url": f"/data/ncd?ncdid={document_id}&ncdver=1",
    }


class TestNCDDocument:
    def test_public_url_is_the_website_page_not_the_api_path(self):
        doc = NCDDocument(
            document_id=108,
            document_display_id="100.3",
            title="Esophageal pH",
            document_version=1,
        )
        assert doc.public_url == (
            "https://www.cms.gov/medicare-coverage-database"
            "/view/ncd.aspx?ncdid=108&ncdver=1"
        )

    @pytest.mark.parametrize("version", [None, "x", []])
    def test_public_url_leaves_out_a_version_it_does_not_have(self, version):
        doc = NCDDocument(108, "100.3", "Esophageal pH", document_version=version)
        assert doc.public_url == (
            "https://www.cms.gov/medicare-coverage-database/view/ncd.aspx?ncdid=108"
        )

    def test_citation_of_a_report_record_links_to_the_website_page(self):
        doc = _parse_ncd_record(_ncd_record(document_id=220))
        assert doc is not None
        citation = doc.as_citation()
        assert "/view/ncd.aspx?ncdid=220&ncdver=1)" in citation
        assert "/data/ncd" not in citation

    def test_as_citation_includes_display_id_and_title(self):
        doc = NCDDocument(
            document_id=220,
            document_display_id="220.5",
            title="Magnetic Resonance Imaging",
        )
        text = doc.as_citation(medicare_plan=False)
        assert "220.5" in text
        assert "Magnetic Resonance Imaging" in text
        assert "Medicare coverage policy" in text
        # Matched on title words, so offered as possibly applicable.
        assert NCD_CITATION_MARKER in text
        assert "only if it fits this case" in text
        # We deliberately don't claim the NCD recognizes the service as
        # covered — NCDs can be non-coverage decisions.
        assert "recognizing this service as covered" not in text
        assert "must follow" not in text

    def test_as_citation_uses_binding_language_for_medicare_plans(self):
        doc = NCDDocument(document_id=220, document_display_id="220.5", title="MRI")
        text = doc.as_citation(medicare_plan=True)
        assert "bound" in text or "must follow" in text


class TestParseNCDRecord:
    def test_parses_valid_record(self):
        doc = _parse_ncd_record(_ncd_record())
        assert doc is not None
        assert doc.document_id == 220
        assert doc.document_display_id == "220.5"
        assert doc.title == "MRI"

    def test_returns_none_for_missing_id(self):
        record = _ncd_record()
        del record["document_id"]
        assert _parse_ncd_record(record) is None

    def test_returns_none_for_missing_title(self):
        record = _ncd_record()
        record["title"] = ""
        assert _parse_ncd_record(record) is None

    def test_returns_none_for_non_int_id(self):
        record = _ncd_record()
        record["document_id"] = "not-a-number"
        assert _parse_ncd_record(record) is None


class TestCandidateKeywords:
    def test_dedupes_case_insensitively(self):
        assert _candidate_keywords("MRI", "mri") == ["MRI"]

    def test_preserves_order(self):
        assert _candidate_keywords("MRI", "Cancer") == ["MRI", "Cancer"]

    def test_skips_empty(self):
        assert _candidate_keywords("", None) == []
        assert _candidate_keywords("  ", "  ") == []


class TestTokenize:
    def test_drops_stopwords(self):
        assert _tokenize("MRI of the Brain") == ["mri", "brain"]

    def test_lowercases(self):
        assert _tokenize("Cancer") == ["cancer"]

    def test_drops_short_tokens(self):
        # length-1 alphanumeric should be dropped
        assert "a" not in _tokenize("a brain")

    def test_handles_punctuation(self):
        assert _tokenize("MRI/CT, brain") == ["mri", "ct", "brain"]


class TestFilterByKeyword:
    def _docs(self, *titles):
        return [
            NCDDocument(document_id=i, document_display_id=str(i), title=t)
            for i, t in enumerate(titles, start=1)
        ]

    def test_multi_word_input_matches_titles_with_overlapping_tokens(self):
        # The original substring matcher would have failed: "MRI brain"
        # is not a substring of "MRI of the Brain".
        docs = self._docs(
            "Acupuncture",
            "MRI of the Brain",
            "MRI for Spinal Cord",
            "Magnetic Resonance Imaging — Brain",
        )
        results = _filter_by_keyword(docs, "MRI brain", max_results=5)
        titles = [d.title for d in results]
        assert "MRI of the Brain" in titles
        assert "Acupuncture" not in titles

    def test_ranks_higher_token_overlap_first(self):
        docs = self._docs(
            "Brain Imaging",  # 1 match for "MRI brain"
            "MRI of the Brain",  # 2 matches
        )
        results = _filter_by_keyword(docs, "MRI brain", max_results=2)
        assert results[0].title == "MRI of the Brain"

    def test_returns_empty_when_no_useful_tokens(self):
        docs = self._docs("MRI Brain")
        # only stopwords / tokens too short
        assert _filter_by_keyword(docs, "of the", max_results=5) == []

    def test_returns_empty_for_blank_input(self):
        docs = self._docs("MRI Brain")
        assert _filter_by_keyword(docs, "", max_results=5) == []

    def test_one_shared_word_is_not_a_match(self):
        # "air" alone pulled in an unrelated bed policy for an air
        # ambulance denial.
        docs = self._docs("Air-Fluidized Bed")
        assert _filter_by_keyword(docs, "air ambulance", max_results=5) == []

    def test_generic_medical_word_is_not_a_match(self):
        # Applied behavior analysis shares only "analysis" with this title.
        docs = self._docs("Hair Analysis")
        assert _filter_by_keyword(docs, "applied behavior analysis", 5) == []
        assert _filter_by_keyword(docs, "ABA therapy", max_results=5) == []

    def test_generic_word_dropped_query_needs_the_whole_title(self):
        # "speech therapy" is just "speech" once "therapy" is dropped; a
        # title with more than that subject is not a match.
        docs = self._docs("Speech Generating Devices")
        assert _filter_by_keyword(docs, "speech therapy", max_results=5) == []

    def test_title_named_in_full_by_the_query_matches(self):
        docs = self._docs("Ambulance Services", "Air-Fluidized Bed")
        results = _filter_by_keyword(docs, "air ambulance", max_results=5)
        assert [d.title for d in results] == ["Ambulance Services"]

    def test_genuine_match_still_found(self):
        docs = self._docs(
            "Hyperbaric Oxygen Therapy",
            "Oxygen for Home Use",
            "Hair Analysis",
        )
        results = _filter_by_keyword(
            docs, "hyperbaric oxygen therapy for diabetic wounds", max_results=5
        )
        assert [d.title for d in results] == ["Hyperbaric Oxygen Therapy"]

    def test_long_query_finds_a_short_title_it_mostly_names(self):
        docs = self._docs(
            "Cardiac Rehabilitation Programs",  # two of its three words
            "Knee Replacement Surgery",  # only "replacement"; surgery is generic
            "Total Joint Replacement Surgery of the Hip",  # two of four
        )
        results = _filter_by_keyword(
            docs,
            "cardiac rehabilitation after valve replacement surgery",
            max_results=5,
        )
        assert [d.title for d in results] == ["Cardiac Rehabilitation Programs"]

    def test_ranks_by_share_of_the_query_covered(self):
        docs = self._docs(
            "MRI",  # all of the title, half the query
            "MRI of the Brain",  # all of the query
        )
        results = _filter_by_keyword(docs, "MRI brain", max_results=2)
        assert [d.title for d in results] == ["MRI of the Brain", "MRI"]

    def test_plural_and_singular_count_as_the_same_word(self):
        docs = self._docs("Knee Replacement Surgery")
        results = _filter_by_keyword(docs, "knee replacements", max_results=5)
        assert [d.title for d in results] == ["Knee Replacement Surgery"]

    def test_one_word_query_needs_a_title_of_that_word(self):
        docs = self._docs("Speech Generating Devices", "Speech")
        results = _filter_by_keyword(docs, "speech", max_results=5)
        assert [d.title for d in results] == ["Speech"]

    def test_exactly_half_of_the_query_is_not_most(self):
        # Two of four query words, and two of four title words.
        docs = self._docs("Total Joint Replacement Surgery of the Hip")
        results = _filter_by_keyword(
            docs, "shoulder joint replacement revision", max_results=5
        )
        assert results == []

    def test_a_retired_ncd_is_never_matched(self):
        docs = self._docs(
            "Cardiac Rehabilitation Programs - RETIRED",
            "Intensive Cardiac Rehabilitation (ICR) Programs",
            "PET Scans (RETIRED)",
        )
        results = _filter_by_keyword(docs, "cardiac rehabilitation", max_results=3)
        assert [d.title for d in results] == [
            "Intensive Cardiac Rehabilitation (ICR) Programs"
        ]
        assert _filter_by_keyword(docs, "PET scans", max_results=3) == []

    def test_a_plural_ache_matches_its_singular(self):
        docs = self._docs("Migraine Headache Treatment")
        assert _filter_by_keyword(docs, "migraine headaches", max_results=3) == docs


class TestSingular:
    def test_plain_plurals(self):
        assert _singular("replacements") == "replacement"
        assert _singular("therapies") == "therapy"
        assert _singular("patches") == "patch"
        assert _singular("headaches") == "headache"
        assert _singular("backaches") == "backache"
        assert _singular("x") == "x"

    def test_singular_words_ending_in_s_are_kept(self):
        for word in ("analysis", "diabetes", "lupus", "bypass", "pancreas"):
            assert _singular(word) == word

    def test_irregular_words(self):
        assert _singular("lens") == "lens"
        assert _singular("lenses") == "lens"
        assert _singular("axes") == "axis"
        assert _singular("process") == "process"
        assert _singular("processes") == "process"
        assert _singular("metastases") == "metastasis"
        assert _singular("prognoses") == "prognosis"
        assert _singular("stenoses") == "stenosis"

    def test_lens_and_lenses_match(self):
        docs = [
            NCDDocument(
                document_id=1, document_display_id="1", title="Intraocular Lenses"
            )
        ]
        results = _filter_by_keyword(docs, "intraocular lens", max_results=5)
        assert [d.title for d in results] == ["Intraocular Lenses"]

    def test_generic_words_are_dropped_in_either_form(self):
        assert _meaningful_tokens("therapies and treatments") == []


class TestCMSCoverageClientSearch:
    @pytest.mark.asyncio
    async def test_search_ncds_filters_by_title_keyword(self):
        client = CMSCoverageClient(base_url="http://test.invalid")
        mock_http = MagicMock()
        mock_http.is_closed = False
        mock_http.get = AsyncMock(
            return_value=_make_response(
                200,
                _ncd_payload(
                    [
                        _ncd_record(
                            document_id=11, display_id="30.3", title="Acupuncture"
                        ),
                        _ncd_record(
                            document_id=220,
                            display_id="220.6",
                            title="MRI of the Brain",
                        ),
                        _ncd_record(
                            document_id=222,
                            display_id="220.5",
                            title="MRI for Spinal Cord",
                        ),
                    ]
                ),
            )
        )
        client._client = mock_http

        results = await client.search_ncds("MRI brain", max_results=5)

        assert {r.document_id for r in results} == {220}

    @pytest.mark.asyncio
    async def test_search_ncds_returns_empty_for_blank_keyword(self):
        client = CMSCoverageClient(base_url="http://test.invalid")
        client._client = MagicMock()
        assert await client.search_ncds("") == []
        assert await client.search_ncds("   ") == []

    @pytest.mark.asyncio
    async def test_search_ncds_caches_report(self):
        client = CMSCoverageClient(base_url="http://test.invalid")
        mock_http = MagicMock()
        mock_http.is_closed = False
        mock_http.get = AsyncMock(
            return_value=_make_response(
                200, _ncd_payload([_ncd_record(title="MRI Brain")])
            )
        )
        client._client = mock_http

        await client.search_ncds("MRI")
        await client.search_ncds("MRI")

        assert mock_http.get.call_count == 1

    @pytest.mark.asyncio
    async def test_search_ncds_returns_empty_on_http_error(self):
        client = CMSCoverageClient(base_url="http://test.invalid")
        mock_http = MagicMock()
        mock_http.is_closed = False
        mock_http.get = AsyncMock(return_value=_make_response(500, {}))
        client._client = mock_http

        results = await client.search_ncds("MRI")

        assert results == []

    @pytest.mark.asyncio
    async def test_search_ncds_returns_empty_on_timeout(self):
        client = CMSCoverageClient(base_url="http://test.invalid")
        mock_http = MagicMock()
        mock_http.is_closed = False
        mock_http.get = AsyncMock(side_effect=httpx.TimeoutException("slow"))
        client._client = mock_http

        results = await client.search_ncds("MRI")

        assert results == []

    @pytest.mark.asyncio
    async def test_search_ncds_serves_cached_report_during_outage(self):
        # Successful first call populates the in-process cache, expiring the
        # report_cached_at so the next call retries the network. When the
        # network call fails, we fall back to the cached report instead of
        # zeroing out citations.
        client = CMSCoverageClient(base_url="http://test.invalid")
        mock_http = MagicMock()
        mock_http.is_closed = False
        mock_http.get = AsyncMock(
            return_value=_make_response(
                200, _ncd_payload([_ncd_record(title="MRI Brain")])
            )
        )
        client._client = mock_http

        first = await client.search_ncds("MRI brain")
        assert len(first) == 1

        # Force the report-cache TTL to expire and simulate an outage
        client._ncd_report_cached_at = 0.0
        mock_http.get = AsyncMock(side_effect=httpx.RequestError("outage"))

        second = await client.search_ncds("MRI brain")

        assert {d.document_id for d in second} == {d.document_id for d in first}


def _run_on_a_new_loop(coro):
    """Run on an event loop that is closed afterwards, as a background
    citation run does."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class TestClientPerEventLoop:
    @pytest.fixture
    def built(self):
        """The HTTP clients built, in order, none of them real."""
        clients = []

        def build(**_kwargs):
            http = MagicMock(is_closed=False)
            clients.append(http)
            return http

        with patch(
            "fighthealthinsurance.cms_coverage_api.httpx.AsyncClient",
            side_effect=build,
        ):
            yield clients

    def test_a_new_loop_gets_a_client_of_its_own(self, built):
        client = CMSCoverageClient(base_url="http://test.invalid")
        first = _run_on_a_new_loop(client._get_client())
        second = _run_on_a_new_loop(client._get_client())
        assert built == [first, second]
        assert first is not second

    def test_one_loop_keeps_its_client(self, built):
        client = CMSCoverageClient(base_url="http://test.invalid")

        async def twice():
            return await client._get_client(), await client._get_client()

        first, second = _run_on_a_new_loop(twice())
        assert first is second
        assert len(built) == 1

    def test_a_list_read_on_one_loop_is_kept_for_the_next(self, built):
        client = CMSCoverageClient(base_url="http://test.invalid")

        async def load():
            http = await client._get_client()
            http.get = AsyncMock(
                return_value=_make_response(200, _ncd_payload([_ncd_record()]))
            )
            return await client.load_report()

        _run_on_a_new_loop(load())
        records, complete = _run_on_a_new_loop(load())
        assert len(records) == 1 and complete
        built[0].get.assert_awaited_once()
        built[1].get.assert_not_awaited()


class TestLoadReport:
    def _client(self, payload):
        client = CMSCoverageClient(base_url="http://test.invalid")
        mock_http = MagicMock()
        mock_http.is_closed = False
        mock_http.get = AsyncMock(return_value=_make_response(200, payload))
        client._client = mock_http
        return client

    @pytest.mark.asyncio
    async def test_fresh_empty_report_is_valid(self):
        client = self._client(_ncd_payload([]))
        assert await client.load_report() == ([], True)

    @pytest.mark.asyncio
    async def test_expired_report_served_in_an_outage_is_not_valid(self):
        client = self._client(_ncd_payload([_ncd_record(title="MRI Brain")]))
        records, valid = await client.load_report()
        assert valid and len(records) == 1
        # Past its TTL, as when a refresh failed and the old report is served.
        client._ncd_report_cached_at = time.monotonic() - client._NCD_REPORT_TTL - 1
        client._client.get = AsyncMock(side_effect=httpx.RequestError("outage"))
        records, valid = await client.load_report()
        assert len(records) == 1
        assert not valid

    @pytest.mark.asyncio
    async def test_malformed_response_is_not_a_report(self):
        client = self._client({"meta": {}})
        assert await client.load_report() == ([], False)
        assert client._ncd_report_cache is None

    @pytest.mark.asyncio
    async def test_report_whose_records_all_fail_to_parse_is_not_a_report(self):
        client = self._client({"data": [{"title": "no id"}, {"document_id": 3}]})
        assert await client.load_report() == ([], False)
        assert client._ncd_report_cache is None


class TestPartlyParsedReport:
    @pytest.mark.asyncio
    async def test_report_that_lost_a_record_is_searched_but_incomplete(self):
        # One valid unrelated record, and a relevant one with no document_id.
        payload = {
            "data": [
                _ncd_record(document_id=11, title="Acupuncture"),
                {"title": "Hyperbaric Oxygen", "document_display_id": "20.29"},
            ]
        }
        client = CMSCoverageClient(base_url="http://test.invalid")
        mock_http = MagicMock()
        mock_http.is_closed = False
        mock_http.get = AsyncMock(return_value=_make_response(200, payload))
        client._client = mock_http

        with patch(
            "fighthealthinsurance.cms_coverage_api.get_cms_coverage_client",
            return_value=client,
        ):
            fresh = await get_cms_coverage_citations("hyperbaric oxygen", None)
            from_cache = await get_cms_coverage_citations("hyperbaric oxygen", None)

        assert mock_http.get.await_count == 1  # the second came from the cache
        for result in (fresh, from_cache):
            assert result == []
            assert not result.complete


class TestNonDictRecords:
    def test_a_non_dict_record_is_not_a_record(self):
        from fighthealthinsurance.cms_coverage_api import _parse_ncd_record

        for record in ("Acupuncture", 11, None, ["title"]):
            assert _parse_ncd_record(record) is None

    @pytest.mark.asyncio
    async def test_a_report_with_a_non_dict_record_is_searched_but_incomplete(self):
        payload = {"data": [_ncd_record(document_id=11, title="Acupuncture"), "junk"]}
        client = CMSCoverageClient(base_url="http://test.invalid")
        mock_http = MagicMock()
        mock_http.is_closed = False
        mock_http.get = AsyncMock(return_value=_make_response(200, payload))
        client._client = mock_http
        records, complete = await client.load_report()
        assert [r.title for r in records] == ["Acupuncture"]
        assert complete is False


class TestGetCMSCoverageCitations:
    @pytest.mark.asyncio
    @patch("fighthealthinsurance.cms_coverage_api.get_cms_coverage_client")
    async def test_returns_empty_when_keywords_blank(self, mock_get_client):
        result = await get_cms_coverage_citations(None, None)
        assert result == []
        mock_get_client.assert_not_called()

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.cms_coverage_api.get_cms_coverage_client")
    async def test_returns_empty_when_search_returns_nothing(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.fetch_ncd_text = AsyncMock(return_value="")
        mock_client.load_report = AsyncMock(return_value=([], True))
        mock_get_client.return_value = mock_client

        result = await get_cms_coverage_citations("MRI", "headache")

        assert result == []
        assert result.complete

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.cms_coverage_api.get_cms_coverage_client")
    async def test_dedupes_across_keywords_by_document_id(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.fetch_ncd_text = AsyncMock(return_value="")

        ncd = NCDDocument(
            document_id=220,
            document_display_id="220.5",
            title="Magnetic Resonance Imaging",
        )
        # Both the procedure and the diagnosis match the same NCD.
        mock_client.load_report = AsyncMock(return_value=([ncd], True))
        mock_get_client.return_value = mock_client

        citations = await get_cms_coverage_citations(
            procedure="magnetic resonance imaging",
            diagnosis="resonance imaging",
            max_results=5,
        )

        assert len(citations) == 1

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.cms_coverage_api.get_cms_coverage_client")
    async def test_one_report_serves_both_keywords(self, mock_get_client):
        # The report is loaded once, so a failure can't fall on the
        # procedure search alone while the diagnosis search succeeds.
        mock_client = MagicMock()
        mock_client.fetch_ncd_text = AsyncMock(return_value="")
        ncd = NCDDocument(
            document_id=11, document_display_id="20.29", title="Hyperbaric Oxygen"
        )
        mock_client.load_report = AsyncMock(return_value=([ncd], True))
        mock_get_client.return_value = mock_client

        result = await get_cms_coverage_citations(
            "hyperbaric oxygen", "diabetic foot ulcer"
        )

        mock_client.load_report.assert_awaited_once()
        assert len(result) == 1
        assert result.complete

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.cms_coverage_api.get_cms_coverage_client")
    async def test_lookup_on_an_invalid_report_is_incomplete(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.fetch_ncd_text = AsyncMock(return_value="")
        mock_client.load_report = AsyncMock(return_value=([], False))
        mock_get_client.return_value = mock_client

        result = await get_cms_coverage_citations("MRI brain", "headache")

        assert result == []
        assert not result.complete

    @pytest.mark.asyncio
    async def test_failed_procedure_fetch_cannot_store_an_empty_result(self):
        # Path A end to end: the first fetch fails, then the report comes
        # back. Before, the procedure search hit the failure and the
        # diagnosis search the good report, and [] looked finished.
        client = CMSCoverageClient(base_url="http://test.invalid")
        mock_http = MagicMock()
        mock_http.is_closed = False
        mock_http.get = AsyncMock(
            side_effect=[
                httpx.RequestError("outage"),
                _make_response(
                    200, _ncd_payload([_ncd_record(title="Hyperbaric Oxygen")])
                ),
                # The matched NCD's text, read for its excerpt.
                _make_response(
                    200, _ncd_payload([{"indications_limitations": "Covered."}])
                ),
            ]
        )
        client._client = mock_http
        with patch(
            "fighthealthinsurance.cms_coverage_api.get_cms_coverage_client",
            return_value=client,
        ):
            first = await get_cms_coverage_citations(
                "hyperbaric oxygen", "diabetic foot ulcer"
            )
            second = await get_cms_coverage_citations(
                "hyperbaric oxygen", "diabetic foot ulcer"
            )

        assert first == [] and not first.complete
        assert len(second) == 1 and second.complete

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.cms_coverage_api.get_cms_coverage_client")
    async def test_medicare_plan_uses_binding_language(self, mock_get_client):
        mock_client = MagicMock()
        mock_client.fetch_ncd_text = AsyncMock(return_value="")
        ncd = NCDDocument(
            document_id=220,
            document_display_id="220.5",
            title="MRI",
        )
        mock_client.load_report = AsyncMock(return_value=([ncd], True))
        mock_get_client.return_value = mock_client

        commercial = await get_cms_coverage_citations("MRI", None, medicare_plan=False)
        medicare = await get_cms_coverage_citations("MRI", None, medicare_plan=True)

        assert "bound" in medicare[0]
        assert "bound" not in commercial[0]


def _docs(*titles):
    return [
        NCDDocument(document_id=i, document_display_id=str(i), title=t)
        for i, t in enumerate(titles, start=1)
    ]


def _titles(docs, keyword, max_results=5):
    return [d.title for d in _filter_by_keyword(docs, keyword, max_results)]


class TestAbbreviations:
    def test_an_abbreviation_finds_the_title_that_spells_it_out(self):
        docs = _docs("Magnetic Resonance Imaging", "Acupuncture")
        assert _titles(docs, "MRI") == ["Magnetic Resonance Imaging"]
        assert _titles(docs, "MRI brain") == ["Magnetic Resonance Imaging"]

    def test_a_spelled_out_query_finds_the_abbreviated_title(self):
        docs = _docs("Lumbar MRI", "Acupuncture")
        assert _titles(docs, "magnetic resonance imaging of the lumbar spine") == [
            "Lumbar MRI"
        ]

    def test_an_abbreviation_is_one_word_not_the_words_it_stands_for(self):
        # Half of "MRI brain", as before abbreviations were spelled out.
        docs = _docs("MRI for Spinal Cord")
        assert _titles(docs, "MRI brain") == []

    def test_an_abbreviation_alone_finds_a_longer_title_about_it(self):
        docs = _docs(
            "Continuous Positive Airway Pressure (CPAP) Therapy For "
            "Obstructive Sleep Apnea (OSA)",
            "Air-Fluidized Bed",
        )
        assert len(_titles(docs, "CPAP")) == 1

    def test_a_four_letter_abbreviation_is_learned_from_the_titles(self):
        docs = _docs("Left Atrial Appendage Closure (LAAC)")
        assert _titles(docs, "LAAC") == ["Left Atrial Appendage Closure (LAAC)"]

    def test_a_three_letter_abbreviation_is_not_learned_from_the_titles(self):
        # "CAR" is a word; a car accident is not CAR T-cell therapy.
        docs = _docs("Chimeric Antigen Receptor (CAR) T-cell Therapy")
        assert _titles(docs, "injuries from a car accident") == []

    def test_a_title_abbreviation_that_is_a_word_is_not_learned(self):
        docs = _docs("Transcutaneous Electrical Nerve Stimulators (TENS)")
        assert _titles(docs, "tens of visits") == []
        assert len(_titles(docs, "TENS unit")) == 1

    def test_an_abbreviation_two_titles_spell_differently_is_not_learned(self):
        from fighthealthinsurance.cms_coverage_api import _title_acronyms

        assert (
            _title_acronyms(
                ["Some Test Of Pain (STOP)", "Second Trial Of Pacing (STOP)"]
            )
            == {}
        )

    def test_letters_that_are_not_initials_define_nothing(self):
        from fighthealthinsurance.cms_coverage_api import _title_acronyms

        assert (
            _title_acronyms(
                ["Positron Emission Tomography (NaF-18)", "PET Scans (RETIRED)"]
            )
            == {}
        )


class TestLayTermsAndPhrases:
    def test_a_lay_term_finds_the_title_in_cms_words(self):
        docs = _docs(
            "Bariatric Surgery for Treatment of Co-Morbid Conditions Related "
            "to Morbid Obesity",
            "Total Knee Arthroplasty",
        )
        assert len(_titles(docs, "gastric bypass")) == 1
        assert _titles(docs, "knee replacement") == ["Total Knee Arthroplasty"]

    def test_a_title_holding_the_whole_query_matches(self):
        # One specific word beside a generic one: the token rule alone
        # found nothing for "bariatric surgery".
        docs = _docs(
            "Bariatric Surgery for Treatment of Co-Morbid Conditions Related "
            "to Morbid Obesity"
        )
        assert len(_titles(docs, "bariatric surgery")) == 1

    def test_the_whole_query_must_be_consecutive_in_the_title(self):
        docs = _docs("Speech Generating Devices", "Knee Replacement Surgery")
        assert _titles(docs, "speech therapy") == []
        assert _titles(docs, "knee surgery") == []

    def test_pet_is_a_scan_only_when_called_one(self):
        docs = _docs("Positron Emission Tomography (FDG) for Oncologic Conditions")
        assert len(_titles(docs, "PET scan")) == 1
        assert _titles(docs, "pet therapy") == []

    def test_one_specific_word_beside_a_generic_one_must_open_the_title(self):
        docs = _docs(
            "Fecal Occult Blood Test",
            "Epidural Steroid Injections for Pain Management",
            "Hospital and Skilled Nursing Facility Admission Diagnostic Procedures",
        )
        assert _titles(docs, "blood test") == []
        assert _titles(docs, "pain management") == []
        assert _titles(docs, "diagnostic procedure") == []

    def test_an_abbreviation_alone_may_sit_anywhere_in_the_title(self):
        assert _titles(_docs("Lumbar MRI"), "MRI") == ["Lumbar MRI"]


class TestReviewRegressions:
    def test_a_one_word_long_form_is_known(self):
        assert _titles(_docs("Electromyography"), "EMG") == ["Electromyography"]

    def test_dxa_and_dexa_are_one_thing(self):
        docs = _docs("DEXA Scan for Osteoporosis", "Bone (Mineral) Density Studies")
        assert set(_titles(docs, "DXA")) == set(_titles(docs, "DEXA")) != set()

    def test_a_comparison_is_not_taken_for_a_tag(self):
        from fighthealthinsurance.cms_coverage_api import clean_policy_text

        raw = "&lt;p&gt;Covered if BMI &lt; 35 and age &gt; 18.&lt;/p&gt;<!-- x -->"
        assert clean_policy_text(raw) == "Covered if BMI < 35 and age > 18."

    def test_not_excluded_is_not_non_coverage(self):
        text = "Covered when the criteria are met. " * 30 + (
            "Patients with diabetes are not excluded."
        )
        citation = NCDDocument(1, "1.1", "X").as_citation(text=text)
        assert "also lists uses that are not covered" not in citation

    @pytest.mark.asyncio
    async def test_a_malformed_version_is_not_asked_for(self):
        client = CMSCoverageClient(base_url="http://test.invalid")
        client._client = MagicMock(is_closed=False, get=AsyncMock())
        ncd = NCDDocument(1, "1.1", "MRI", document_version=[])  # type: ignore[arg-type]
        assert await client.fetch_ncd_text(ncd) is None
        client._client.get.assert_not_awaited()

    def test_a_comparison_against_a_word_is_not_taken_for_a_tag(self):
        from fighthealthinsurance.cms_coverage_api import clean_policy_text

        raw = (
            "&lt;P class='x'&gt;BMI &lt;baseline and age &gt; 18.&lt;br/&gt;&lt;/P&gt;"
        )
        assert clean_policy_text(raw) == "BMI <baseline and age > 18."

    def test_a_spelled_out_sibling_title_is_not_matched_on_the_spelling(self):
        docs = _docs(
            "Magnetic Resonance Imaging for Spinal Cord",
            "Magnetic Resonance Imaging",
        )
        assert _titles(docs, "MRI brain") == ["Magnetic Resonance Imaging"]

    def test_two_writes_in_one_second_do_not_share_a_stamp(self):
        import datetime

        from fighthealthinsurance.cms_coverage_api import matcher_stamp

        first = datetime.datetime(2026, 1, 1, 12, 0, 0, 1, tzinfo=datetime.UTC)
        assert matcher_stamp(first) != matcher_stamp(first.replace(microsecond=2))

    def test_a_comparison_against_a_tag_name_is_not_taken_for_a_tag(self):
        from fighthealthinsurance.cms_coverage_api import clean_policy_text

        raw = "&lt;p class=&quot;x&quot;&gt;BMI &lt;i and age &gt; 18.&lt;/p&gt;"
        assert clean_policy_text(raw) == "BMI <i and age > 18."

    def test_many_attributes_on_something_that_is_no_tag_do_not_hang(self):
        # A quoted value could also be read as an unquoted one, so a run of
        # attributes with no closing ">" was tried every which way.
        import time

        from fighthealthinsurance.cms_coverage_api import clean_policy_text

        raw = "<p" + ' x="a"' * 40 + "<"
        started = time.monotonic()
        clean_policy_text(raw)
        assert time.monotonic() - started < 1

    def test_no_patient_is_excluded_is_not_non_coverage(self):
        text = "Covered when the criteria are met. " * 30 + "No patient is excluded."
        citation = NCDDocument(1, "1.1", "X").as_citation(text=text)
        assert "also lists uses that are not covered" not in citation

    def test_a_dexa_query_finds_a_dxa_title(self):
        assert _titles(_docs("DXA Scan for Osteoporosis"), "DEXA") == [
            "DXA Scan for Osteoporosis"
        ]

    @pytest.mark.asyncio
    async def test_a_report_that_came_in_pages_is_not_complete(self):
        payload = _ncd_payload([_lcd_record()])
        payload["meta"] = {"next_token": "abc"}
        client = CMSCoverageClient(base_url="http://test.invalid")
        client._client = MagicMock(
            is_closed=False, get=AsyncMock(return_value=_make_response(200, payload))
        )
        records, complete = await client.load_lcd_report(6)
        assert len(records) == 1 and complete is False

    def test_text_without_a_space_is_still_cut(self):
        from fighthealthinsurance.cms_coverage_api import EXCERPT_CUT, _excerpt

        assert _excerpt("x" * 900) == "x" * 700 + EXCERPT_CUT

    def test_non_coverage_right_at_the_cut_is_flagged(self):
        text = "word " * 139 + "Non-covered indications: " + "x" * 50
        citation = NCDDocument(1, "1.1", "X").as_citation(text=text)
        assert "also lists uses that are not covered" in citation


class TestSiblingTitles:
    """Words we add to the query (an abbreviation spelled out, CMS's term
    for a lay one) must not find the policy next door."""

    def test_knee_and_hip(self):
        docs = _docs(
            "Total Knee Arthroplasty",
            "Total Hip Arthroplasty",
            "Total Joint Arthroplasty",
        )
        assert _titles(docs, "knee replacement") == ["Total Knee Arthroplasty"]
        assert _titles(docs, "hip replacement") == ["Total Hip Arthroplasty"]
        assert _titles(docs, "ankle joint replacement") == ["Total Joint Arthroplasty"]

    def test_aortic_and_tricuspid_valves(self):
        docs = _docs(
            "Transcatheter Aortic Valve Replacement (TAVR)",
            "Transcatheter Tricuspid Valve Replacement (TTVR)",
        )
        assert _titles(docs, "TAVR") == [
            "Transcatheter Aortic Valve Replacement (TAVR)"
        ]

    def test_vagus_and_other_nerve_stimulation(self):
        docs = _docs(
            "Vagus Nerve Stimulation (VNS)",
            "Sacral Nerve Stimulation For Urinary Incontinence",
            "Electrical Nerve Stimulators",
        )
        assert _titles(docs, "VNS") == ["Vagus Nerve Stimulation (VNS)"]

    def test_ct_is_not_every_title_with_computed_tomography_in_it(self):
        docs = _docs(
            "Computed Tomography",
            "Single Photon Emission Computed Tomography (SPECT)",
            "Lung Cancer Screening with Low Dose Computed Tomography (LDCT)",
        )
        for query in ("CT", "CT scan", "cat scan", "chest CT"):
            assert _titles(docs, query) == ["Computed Tomography"], query
        assert _titles(docs, "PET scan") == []

    def test_assist_devices(self):
        docs = _docs("Ventricular Assist Devices", "Respiratory Assist Devices")
        assert _titles(docs, "LVAD") == ["Ventricular Assist Devices"]

    def test_a_spelled_out_abbreviation_still_finds_a_title_it_covers(self):
        docs = _docs("Bone (Mineral) Density Studies", "Glucose Monitors")
        assert _titles(docs, "DEXA") == ["Bone (Mineral) Density Studies"]
        assert _titles(docs, "CGM") == ["Glucose Monitors"]

    def test_mra_finds_the_mri_policy_that_covers_it(self):
        docs = _docs("Magnetic Resonance Imaging", "MR-guided Focused Ultrasound")
        assert _titles(docs, "MRA") == ["Magnetic Resonance Imaging"]


class TestPolicyText:
    def test_escaped_html_becomes_plain_text(self):
        from fighthealthinsurance.cms_coverage_api import clean_policy_text

        raw = (
            "&lt;p&gt;&lt;strong&gt;B.&amp;nbsp;Nationally Covered "
            "Indications&lt;&sol;strong&gt;&lt;&sol;p&gt;\r\n&lt;p&gt;The "
            "patient&amp;#39;s BMI is &amp;ge; 35.&lt;&sol;p&gt;"
        )
        assert clean_policy_text(raw) == (
            "B. Nationally Covered Indications The patient's BMI is ≥ 35."
        )

    def test_anything_but_text_is_empty(self):
        from fighthealthinsurance.cms_coverage_api import clean_policy_text

        assert clean_policy_text(None) == ""
        assert clean_policy_text(12) == ""

    def test_citation_quotes_an_excerpt_and_says_it_is_one(self):
        ncd = NCDDocument(document_id=1, document_display_id="20.29", title="HBO")
        citation = ncd.as_citation(text="Covered for acute carbon monoxide.")
        assert '"Covered for acute carbon monoxide."' in citation
        assert "An excerpt only" in citation
        assert NCD_CITATION_MARKER in citation

    def test_citation_without_text_is_the_bare_pointer(self):
        ncd = NCDDocument(document_id=1, document_display_id="20.29", title="HBO")
        assert "Excerpt" not in ncd.as_citation()
        assert "Excerpt" not in ncd.as_citation(text="")

    def test_a_long_text_is_cut_at_a_sentence(self):
        from fighthealthinsurance.cms_coverage_api import NCD_EXCERPT_CHARS

        sentence = "Coverage applies when the criteria are met. "
        text = sentence * 40
        citation = NCDDocument(1, "1.1", "X").as_citation(text=text)
        quoted = citation.split('Coverage": "')[1].split('" (An excerpt')[0]
        assert len(quoted) <= NCD_EXCERPT_CHARS + len(" [...]")
        # Marked where it stops, so it can't read as the whole text.
        assert quoted.endswith("met. [...]")

    def test_a_list_is_not_cut_at_a_semicolon_as_if_it_ended_there(self):
        text = "Must meet all of the following: " + "one more criterion; " * 60
        citation = NCDDocument(1, "1.1", "X").as_citation(text=text)
        quoted = citation.split('Coverage": "')[1].split('" (An excerpt')[0]
        assert quoted.endswith(" [...]")
        assert not quoted.endswith("; [...]")

    def test_a_text_that_fits_is_not_marked_as_cut(self):
        citation = NCDDocument(1, "1.1", "X").as_citation(text="Covered for A.")
        assert "[...]" not in citation

    @pytest.mark.parametrize(
        "later",
        [
            "Hemoperfusion is not a covered service.",
            "It will not be covered in these patients.",
            "It is not considered reasonable and necessary.",
            "Claims are denied as not reasonable and necessary.",
            "Reimbursement may not be made for this use.",
        ],
    )
    def test_other_wordings_of_non_coverage_are_flagged(self, later):
        text = "Covered for A. " * 60 + later
        citation = NCDDocument(1, "1.1", "X").as_citation(text=text)
        assert "also lists uses that are not covered" in citation

    def test_non_covered_uses_past_the_excerpt_are_flagged(self):
        text = "Covered for A. " * 60 + "C. Nationally Non-Covered Indications."
        citation = NCDDocument(1, "1.1", "X").as_citation(text=text)
        assert "also lists uses that are not covered" in citation
        short = NCDDocument(1, "1.1", "X").as_citation(text="This is not covered.")
        assert "also lists" not in short

    @pytest.mark.parametrize(
        "later",
        [
            "C. Nationally Non-Covered Indications N/A D. Other Contractors may decide.",
            "C. Nationally Non-Covered Indications: None. D. Other",
            "C. Nationally Noncovered Indications Not applicable D. Other",
            "Items that may be covered or non-covered according to the existing "
            "national coverage determination.",
        ],
    )
    def test_text_that_lists_no_non_covered_use_is_not_flagged(self, later):
        text = "Covered for A. " * 60 + later
        citation = NCDDocument(1, "1.1", "X").as_citation(text=text)
        assert "Past this excerpt" not in citation

    @pytest.mark.parametrize(
        "later",
        [
            "C. Nationally Non-Covered Indications 1. Use for B. D. Other",
            "C. Nationally Non-Covered Indications N/A D. Other Use for B is "
            "non-covered.",
        ],
    )
    def test_a_non_covered_use_under_or_after_the_heading_is_flagged(self, later):
        text = "Covered for A. " * 60 + later
        citation = NCDDocument(1, "1.1", "X").as_citation(text=text)
        assert "Past this excerpt" in citation

    def test_double_quotes_in_the_text_do_not_end_the_quotation(self):
        citation = NCDDocument(1, "1.1", "X").as_citation(
            text='The "device" is covered.'
        )
        assert "\"The 'device' is covered.\"" in citation


class TestFetchNCDText:
    def _client(self, *responses):
        client = CMSCoverageClient(base_url="http://test.invalid")
        client._client = MagicMock(
            is_closed=False, get=AsyncMock(side_effect=responses)
        )
        return client

    @pytest.mark.asyncio
    async def test_reads_the_text_by_id_and_version_and_keeps_it(self):
        client = self._client(
            _make_response(
                200,
                _ncd_payload(
                    [{"indications_limitations": "&lt;p&gt;Covered.&lt;&sol;p&gt;"}]
                ),
            )
        )
        ncd = NCDDocument(
            177, "220.2", "Magnetic Resonance Imaging", document_version=6
        )

        assert await client.fetch_ncd_text(ncd) == "Covered."
        assert await client.fetch_ncd_text(ncd) == "Covered."

        client._client.get.assert_awaited_once_with(
            "/v1/data/ncd", params={"ncdid": 177, "ncdver": 6}
        )

    @pytest.mark.asyncio
    async def test_a_failed_read_is_none_and_is_tried_again(self):
        client = self._client(
            httpx.RequestError("outage"),
            _make_response(200, _ncd_payload([{"indications_limitations": ""}])),
        )
        ncd = NCDDocument(177, "220.2", "MRI", document_version=6)
        assert await client.fetch_ncd_text(ncd) is None
        assert await client.fetch_ncd_text(ncd) == ""

    @pytest.mark.asyncio
    async def test_a_record_without_the_text_field_is_not_kept_as_empty(self):
        client = self._client(
            _make_response(200, _ncd_payload([{}])),
            _make_response(
                200, _ncd_payload([{"indications_limitations": "Covered."}])
            ),
        )
        ncd = NCDDocument(177, "220.2", "MRI", document_version=6)
        assert await client.fetch_ncd_text(ncd) is None
        assert await client.fetch_ncd_text(ncd) == "Covered."

    @pytest.mark.asyncio
    async def test_an_ncd_without_a_version_is_not_asked_for(self):
        client = self._client()
        assert await client.fetch_ncd_text(NCDDocument(1, "1.1", "MRI")) is None
        client._client.get.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.cms_coverage_api.get_cms_coverage_client")
    async def test_citations_carry_the_excerpt(self, mock_get_client):
        ncd = NCDDocument(
            177, "220.2", "Magnetic Resonance Imaging", document_version=6
        )
        mock_client = MagicMock()
        mock_client.load_report = AsyncMock(return_value=([ncd], True))
        mock_client.fetch_ncd_text = AsyncMock(return_value="MRI is covered when.")
        mock_get_client.return_value = mock_client

        result = await get_cms_coverage_citations("MRI brain", None)

        assert '"MRI is covered when."' in result[0]
        assert result.complete

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.cms_coverage_api.get_cms_coverage_client")
    async def test_an_unread_text_still_cites_but_is_incomplete(self, mock_get_client):
        ncd = NCDDocument(
            177, "220.2", "Magnetic Resonance Imaging", document_version=6
        )
        mock_client = MagicMock()
        mock_client.load_report = AsyncMock(return_value=([ncd], True))
        mock_client.fetch_ncd_text = AsyncMock(return_value=None)
        mock_get_client.return_value = mock_client

        result = await get_cms_coverage_citations("MRI", None)

        assert len(result) == 1 and "Excerpt" not in result[0]
        assert not result.complete

    @pytest.mark.asyncio
    @patch("fighthealthinsurance.cms_coverage_api.NCD_TEXT_SECONDS", 0.01)
    @patch("fighthealthinsurance.cms_coverage_api.get_cms_coverage_client")
    async def test_a_slow_text_does_not_hold_the_citation_back(self, mock_get_client):
        async def slow(_ncd):
            await asyncio.sleep(5)
            return "too late"

        ncd = NCDDocument(
            177, "220.2", "Magnetic Resonance Imaging", document_version=6
        )
        mock_client = MagicMock()
        mock_client.load_report = AsyncMock(return_value=([ncd], True))
        mock_client.fetch_ncd_text = slow
        mock_get_client.return_value = mock_client

        result = await get_cms_coverage_citations("MRI", None)

        assert len(result) == 1 and "Excerpt" not in result[0]
        assert not result.complete


def _lcd_record(
    document_id=36575,
    title="Total Knee Arthroplasty",
    contractor="Noridian Healthcare Solutions, LLC\r\n(MAC - Part A, MAC - Part B)",
    note="",
    retirement_date="N/A",
):
    return {
        "document_id": document_id,
        "document_version": 4,
        "document_display_id": f"L{document_id}",
        "document_type": "LCD",
        "note": note,
        "title": title,
        "contractor_name_type": contractor,
        "retirement_date": retirement_date,
        "url": (
            "https://www.cms.gov/medicare-coverage-database/view/lcd.aspx"
            f"?lcdid={document_id}&ver=4"
        ),
    }


class TestLCDDocument:
    def test_parses_a_report_record(self):
        from fighthealthinsurance.cms_coverage_api import _parse_lcd_record

        lcd = _parse_lcd_record(_lcd_record())
        assert lcd.document_id == 36575
        assert lcd.document_display_id == "L36575"
        assert lcd.contractor == (
            "Noridian Healthcare Solutions, LLC (MAC - Part A, MAC - Part B)"
        )
        assert lcd.url.endswith("lcdid=36575&ver=4")
        assert lcd.citable

    def test_two_contractors_are_kept_apart(self):
        from fighthealthinsurance.cms_coverage_api import _parse_lcd_record

        lcd = _parse_lcd_record(
            _lcd_record(
                contractor="CGS Administrators, LLC\r\n(DME MAC)\r\n\r\n"
                "Noridian Healthcare Solutions, LLC\r\n(DME MAC)"
            )
        )
        assert lcd.contractor == (
            "CGS Administrators, LLC (DME MAC); "
            "Noridian Healthcare Solutions, LLC (DME MAC)"
        )

    def test_a_url_that_is_not_cms_is_dropped(self):
        from fighthealthinsurance.cms_coverage_api import _parse_lcd_record

        record = _lcd_record()
        record["url"] = "https://example.com/lcd"
        assert _parse_lcd_record(record).url == ""

    def test_malformed_records_are_not_records(self):
        from fighthealthinsurance.cms_coverage_api import _parse_lcd_record

        assert _parse_lcd_record("nope") is None
        assert _parse_lcd_record({"title": "No id"}) is None
        assert _parse_lcd_record({"document_id": "x", "title": "Bad id"}) is None

    @pytest.mark.parametrize(
        "note,retirement_date",
        [
            ("Retired", "01/22/2026"),
            ("Future(Notice Ends 01/23/2027)", "N/A"),
            ("", "02/05/2026"),
        ],
    )
    def test_retired_and_future_lcds_are_never_matched(self, note, retirement_date):
        from fighthealthinsurance.cms_coverage_api import _parse_lcd_record

        lcd = _parse_lcd_record(_lcd_record(note=note, retirement_date=retirement_date))
        assert not lcd.citable
        assert _filter_by_keyword([lcd], "total knee arthroplasty", 3) == []

    def test_an_lcd_whose_notice_period_ended_is_in_force(self):
        from fighthealthinsurance.cms_coverage_api import _parse_lcd_record

        assert _parse_lcd_record(_lcd_record(note="(Notice Ended 10/11/2026)")).citable

    def test_citation_names_the_state_the_contractor_and_the_lcd(self):
        from fighthealthinsurance.cms_coverage_api import _parse_lcd_record

        citation = _parse_lcd_record(_lcd_record()).as_citation("California")
        assert "Local Coverage Determination" in citation
        assert "L36575" in citation
        assert "Noridian Healthcare Solutions" in citation
        assert "lists for California" in citation
        # The list is CMS's; whether this contractor is the patient's is
        # for whoever cites it to check.
        assert "the named contractor is the one for the patient's area" in citation
        assert NCD_CITATION_MARKER in citation
        assert "422.101" not in citation

    def test_medicare_citation_gives_the_rule_that_binds_the_plan(self):
        from fighthealthinsurance.cms_coverage_api import _parse_lcd_record

        citation = _parse_lcd_record(_lcd_record()).as_citation(
            "California", medicare_plan=True
        )
        assert "42 CFR 422.101(b)(3)" in citation
        assert "generally required to follow" in citation

    def test_lcds_with_one_title_share_a_citation(self):
        from fighthealthinsurance.cms_coverage_api import (
            _fold_same_titles,
            _parse_lcd_record,
        )

        records = [
            _parse_lcd_record(_lcd_record(36861, "Polysomnography", "Noridian")),
            _parse_lcd_record(_lcd_record(36839, "Polysomnography", "WPS")),
            _parse_lcd_record(_lcd_record(1, "Polysomnography", note="Retired")),
            _parse_lcd_record(_lcd_record(2, "Cataract Surgery")),
        ]
        folded = _fold_same_titles(records)

        assert [d.title for d in folded] == ["Polysomnography", "Cataract Surgery"]
        citation = folded[0].as_citation("Texas")
        assert "L36861, Noridian" in citation and "L36839, WPS" in citation
        assert "L1," not in citation
        # The report's own records are not changed by folding.
        assert records[0].same_title == []


class TestResolveState:
    @pytest.mark.parametrize(
        "value,expected",
        [
            ("CA", (6, "California")),
            (" ca ", (6, "California")),
            ("New  York", (41, "New York")),
            ("district of columbia", (10, "District of Columbia")),
            ("PR", (46, "Puerto Rico")),
        ],
    )
    def test_abbreviations_and_names(self, value, expected):
        from fighthealthinsurance.cms_coverage_api import resolve_state

        assert resolve_state(value) == expected

    @pytest.mark.parametrize("value", [None, "", "ZZ", "Atlantis", 6, MagicMock()])
    def test_anything_else_is_no_state(self, value):
        from fighthealthinsurance.cms_coverage_api import resolve_state

        assert resolve_state(value) is None

    def test_every_state_id_is_used_once(self):
        from fighthealthinsurance.cms_coverage_api import _STATES

        ids = [state_id for state_id, _name in _STATES.values()]
        assert len(ids) == len(set(ids)) == 56


class TestLCDLookup:
    def _client(self, *responses):
        client = CMSCoverageClient(base_url="http://test.invalid")
        client._client = MagicMock(
            is_closed=False, get=AsyncMock(side_effect=responses)
        )
        return client

    @pytest.mark.asyncio
    async def test_asks_for_one_states_active_lcds_and_keeps_them(self):
        client = self._client(_make_response(200, _ncd_payload([_lcd_record()])))

        first = await client.load_lcd_report(6)
        second = await client.load_lcd_report(6)

        assert first == second
        assert [d.document_id for d in first[0]] == [36575] and first[1]
        client._client.get.assert_awaited_once_with(
            "/v1/reports/local-coverage-final-lcds",
            params={"state_id": 6, "status": "A"},
        )

    @pytest.mark.asyncio
    async def test_each_state_has_its_own_list(self):
        client = self._client(
            _make_response(200, _ncd_payload([_lcd_record(1, "Cataract Surgery")])),
            _make_response(200, _ncd_payload([_lcd_record(2, "Lumbar MRI")])),
        )
        california, _ = await client.load_lcd_report(6)
        texas, _ = await client.load_lcd_report(51)
        assert [d.title for d in california] == ["Cataract Surgery"]
        assert [d.title for d in texas] == ["Lumbar MRI"]

    @pytest.mark.asyncio
    async def test_an_outage_serves_the_last_list_as_incomplete(self):
        client = self._client(
            _make_response(200, _ncd_payload([_lcd_record()])),
            httpx.RequestError("outage"),
        )
        await client.load_lcd_report(6)
        records, at, complete = client._lcd_report_cache[6]
        client._lcd_report_cache[6] = (
            records,
            at - client._LCD_REPORT_TTL - 1,
            complete,
        )

        records, valid = await client.load_lcd_report(6)

        assert len(records) == 1 and not valid

    @pytest.mark.asyncio
    async def test_an_outage_with_no_list_is_empty_and_incomplete(self):
        client = self._client(_make_response(503, {}))
        assert await client.load_lcd_report(6) == ([], False)

    @pytest.mark.asyncio
    async def test_citations_for_a_state(self):
        from fighthealthinsurance.cms_coverage_api import get_lcd_citations

        client = self._client(
            _make_response(
                200,
                _ncd_payload([_lcd_record(), _lcd_record(2, "Cataract Surgery")]),
            )
        )
        with patch(
            "fighthealthinsurance.cms_coverage_api.get_cms_coverage_client",
            return_value=client,
        ):
            result = await get_lcd_citations("knee replacement", "arthritis", "CA")

        assert len(result) == 1 and result.complete
        assert "Total Knee Arthroplasty" in result[0]
        assert "for California" in result[0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", [None, "", "Atlantis"])
    async def test_without_a_known_state_nothing_is_asked(self, state):
        from fighthealthinsurance.cms_coverage_api import get_lcd_citations

        with patch(
            "fighthealthinsurance.cms_coverage_api.get_cms_coverage_client"
        ) as mock_get_client:
            result = await get_lcd_citations("knee replacement", None, state)

        assert result == [] and result.complete
        mock_get_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_failed_list_is_an_incomplete_empty_lookup(self):
        from fighthealthinsurance.cms_coverage_api import get_lcd_citations

        client = self._client(httpx.TimeoutException("slow"))
        with patch(
            "fighthealthinsurance.cms_coverage_api.get_cms_coverage_client",
            return_value=client,
        ):
            result = await get_lcd_citations("knee replacement", None, "TX")

        assert result == [] and not result.complete

    @pytest.mark.asyncio
    async def test_a_contractor_listed_everywhere_is_local_only_at_home(self):
        from fighthealthinsurance.cms_coverage_api import get_lcd_citations

        wps = "WPS Insurance Corporation\r\n(MAC - Part A, MAC - Part B)"
        payload = _ncd_payload(
            [
                _lcd_record(39905, "Cataract Surgery", wps),
                _lcd_record(34203, "Cataract Surgery in Adults", "Noridian"),
            ]
        )
        client = self._client(
            _make_response(200, payload), _make_response(200, payload)
        )
        with patch(
            "fighthealthinsurance.cms_coverage_api.get_cms_coverage_client",
            return_value=client,
        ):
            california = await get_lcd_citations("cataract surgery", None, "CA")
            missouri = await get_lcd_citations("cataract surgery", None, "MO")

        assert len(california) == 1 and "L34203" in california[0]
        assert any("L39905" in c for c in missouri)


def test_without_lcd_citations():
    from fighthealthinsurance.cms_coverage_api import (
        LCD_CITATION_PREFIX,
        _parse_lcd_record,
        without_lcd_citations,
    )

    lcd = _parse_lcd_record(_lcd_record()).as_citation("Texas")
    assert lcd.startswith(LCD_CITATION_PREFIX)
    assert without_lcd_citations(["A study", lcd, {"x": 1}]) == ["A study", {"x": 1}]
    # Nothing to take out, or not a list: nothing to write back.
    assert without_lcd_citations(["A study"]) is None
    assert without_lcd_citations([]) is None
    assert without_lcd_citations(None) is None


class TestCountCoveragePolicies:
    """The nationwide counts the staff dashboard shows."""

    NCDS = [
        {"document_id": 1, "title": "Cochlear Implantation"},
        {"document_id": 2, "title": "Old Thing - RETIRED"},
    ]
    LCDS = [
        {"document_id": 10, "title": "A", "note": "", "retirement_date": "N/A"},
        {"document_id": 10, "title": "A", "note": "", "retirement_date": "N/A"},
        {"document_id": 11, "title": "B", "note": "Future", "retirement_date": "N/A"},
    ]

    async def _count(self, ncds, lcds):
        import httpx

        from fighthealthinsurance import cms_coverage_api

        def answer(request):
            data = ncds if "ncd" in request.url.path else lcds
            return httpx.Response(200 if data else 500, json={"data": data or []})

        made = httpx.AsyncClient(
            base_url="http://cms.invalid", transport=httpx.MockTransport(answer)
        )
        with patch.object(cms_coverage_api.httpx, "AsyncClient", return_value=made):
            return await cms_coverage_api.count_coverage_policies()

    @pytest.mark.asyncio
    async def test_counts_each_policy_in_force_once(self):
        assert await self._count(self.NCDS, self.LCDS) == (1, 1)

    @pytest.mark.asyncio
    async def test_no_count_when_a_list_is_unavailable(self):
        assert await self._count(self.NCDS, None) is None
