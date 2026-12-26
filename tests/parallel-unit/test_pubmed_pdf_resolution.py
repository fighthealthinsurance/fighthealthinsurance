"""Unit tests for the PDF URL resolution methods in PubMedTools."""

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fighthealthinsurance import pubmed_tools
from fighthealthinsurance.pubmed_tools import PubMedTools
from tests.pdf_fixtures import (
    make_pdf_bytes,
    make_shared_long_string_pdf_bytes,
    make_shared_stream_pdf_bytes,
)


@pytest.fixture
def tools():
    return PubMedTools()


def _make_mock_response(
    status=200,
    json_data=None,
    text_data="",
    content=b"",
    content_type="text/html",
    url="https://example.com",
    content_length=None,
):
    """Create a mock aiohttp response with async context manager support."""
    resp = AsyncMock()
    resp.status = status
    resp.headers = {"Content-Type": content_type}
    if content_length is not None:
        resp.headers["Content-Length"] = str(content_length)
    resp.json = AsyncMock(return_value=json_data or {})
    resp.text = AsyncMock(return_value=text_data)
    resp.read = AsyncMock(return_value=content)

    async def iter_chunked(size):
        for start in range(0, len(content), size):
            yield content[start : start + size]

    resp.content = MagicMock()
    resp.content.iter_chunked = iter_chunked
    resp.url = url
    resp.raise_for_status = MagicMock()
    if status >= 400:
        resp.raise_for_status.side_effect = Exception(f"HTTP {status}")
    resp.__aenter__ = AsyncMock(return_value=resp)
    resp.__aexit__ = AsyncMock(return_value=False)
    return resp


def _make_mock_session(responses=None, error=False):
    """Create a mock aiohttp.ClientSession."""
    session = AsyncMock()
    if error:
        session.get = MagicMock(side_effect=Exception("Connection refused"))
        return session
    if responses is None:
        responses = [_make_mock_response()]
    session.get = MagicMock(side_effect=list(responses))
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    return session


def _make_error_session():
    return _make_mock_session(error=True)


class TestExtractPdfUrlFromHtml:
    """Tests for _extract_pdf_url_from_html static method."""

    @pytest.mark.parametrize(
        "html,base_url,expected",
        [
            (
                '<meta name="citation_pdf_url" content="https://example.com/paper.pdf">',
                "https://example.com/article",
                "https://example.com/paper.pdf",
            ),
            (
                '<meta content="https://example.com/paper.pdf" name="citation_pdf_url">',
                "https://example.com/article",
                "https://example.com/paper.pdf",
            ),
            (
                '<META NAME="Citation_PDF_URL" CONTENT="https://example.com/paper.pdf">',
                "https://example.com/article",
                "https://example.com/paper.pdf",
            ),
            (
                '<a href="/downloads/paper.pdf" class="btn">Download PDF</a>',
                "https://publisher.com/article/123",
                "https://publisher.com/downloads/paper.pdf",
            ),
            (
                '<meta name="citation_pdf_url" content="/pdf/12345.pdf">',
                "https://journals.example.com/article/view/1",
                "https://journals.example.com/pdf/12345.pdf",
            ),
            (
                '<meta name="citation_pdf_url" content="https://cdn.example.com/paper.pdf">',
                "https://different-domain.com/article",
                "https://cdn.example.com/paper.pdf",
            ),
            (
                '<a href="/paper.pdf?token=abc123" class="link">Full Text PDF</a>',
                "https://example.com/article",
                "https://example.com/paper.pdf?token=abc123",
            ),
            (
                "<html><body><p>No PDF here</p></body></html>",
                "https://example.com/article",
                None,
            ),
        ],
    )
    def test_extracts_pdf_url(self, html, base_url, expected):
        assert PubMedTools._extract_pdf_url_from_html(html, base_url) == expected


@pytest.mark.asyncio
class TestTryFindit:
    """Tests for _try_findit method."""

    async def test_returns_url_on_success(self, tools):
        mock_src = MagicMock()
        mock_src.url = "https://example.com/article.pdf"
        with patch("fighthealthinsurance.pubmed_tools.sync_to_async") as mock_s2a:
            mock_s2a.return_value = AsyncMock(return_value=mock_src)
            result = await tools._try_findit("12345", timeout_secs=5.0)
        assert result == "https://example.com/article.pdf"

    async def test_returns_none_on_exception(self, tools):
        with patch("fighthealthinsurance.pubmed_tools.sync_to_async") as mock_s2a:
            mock_s2a.return_value = AsyncMock(side_effect=Exception("FindIt error"))
            result = await tools._try_findit("12345", timeout_secs=5.0)
        assert result is None

    async def test_returns_none_when_url_is_none(self, tools):
        mock_src = MagicMock()
        mock_src.url = None
        with patch("fighthealthinsurance.pubmed_tools.sync_to_async") as mock_s2a:
            mock_s2a.return_value = AsyncMock(return_value=mock_src)
            result = await tools._try_findit("12345", timeout_secs=5.0)
        assert result is None


@pytest.mark.asyncio
class TestTryPmc:
    """Tests for _try_pmc method."""

    async def test_returns_pdf_url_when_pmcid_found(self, tools):
        resp = _make_mock_response(json_data={"records": [{"pmcid": "PMC1234567"}]})
        session = _make_mock_session(responses=[resp])
        result = await tools._try_pmc("12345", session, timeout_secs=5.0)
        assert result == "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1234567/pdf/"

    @pytest.mark.parametrize(
        "json_data",
        [
            {"records": [{"pmid": "12345"}]},
            {"records": []},
        ],
    )
    async def test_returns_none_when_no_pmcid(self, tools, json_data):
        resp = _make_mock_response(json_data=json_data)
        session = _make_mock_session(responses=[resp])
        assert await tools._try_pmc("12345", session, timeout_secs=5.0) is None


def _epmc_response(ft_urls):
    """Build an Europe PMC API response wrapping fullTextUrl entries."""
    return {"resultList": {"result": [{"fullTextUrlList": {"fullTextUrl": ft_urls}}]}}


@pytest.mark.asyncio
class TestTryEuropePmc:
    """Tests for _try_europe_pmc method."""

    async def test_returns_pdf_url_when_oa_pdf_found(self, tools):
        resp = _make_mock_response(
            json_data=_epmc_response(
                [
                    {
                        "documentStyle": "pdf",
                        "availabilityCode": "OA",
                        "url": "https://europepmc.org/article/pdf/12345",
                    }
                ]
            )
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_europe_pmc("12345", session, timeout_secs=5.0)
        assert result == "https://europepmc.org/article/pdf/12345"

    async def test_falls_back_to_non_pdf_oa_url(self, tools):
        resp = _make_mock_response(
            json_data=_epmc_response(
                [
                    {
                        "documentStyle": "html",
                        "availabilityCode": "OA",
                        "url": "https://europepmc.org/article/12345",
                    }
                ]
            )
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_europe_pmc("12345", session, timeout_secs=5.0)
        assert result == "https://europepmc.org/article/12345"

    @pytest.mark.parametrize(
        "json_data",
        [
            {"resultList": {"result": []}},
            _epmc_response(
                [
                    {
                        "documentStyle": "pdf",
                        "availabilityCode": "S",
                        "url": "https://publisher.com/paywalled.pdf",
                    }
                ]
            ),
        ],
    )
    async def test_returns_none_when_no_accessible_urls(self, tools, json_data):
        resp = _make_mock_response(json_data=json_data)
        session = _make_mock_session(responses=[resp])
        assert await tools._try_europe_pmc("12345", session, timeout_secs=5.0) is None

    async def test_skips_entry_with_missing_url(self, tools):
        resp = _make_mock_response(
            json_data=_epmc_response(
                [
                    {"documentStyle": "pdf", "availabilityCode": "OA"},
                    {
                        "documentStyle": "html",
                        "availabilityCode": "OA",
                        "url": "https://europepmc.org/article/12345",
                    },
                ]
            )
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_europe_pmc("12345", session, timeout_secs=5.0)
        assert result == "https://europepmc.org/article/12345"


@pytest.mark.asyncio
class TestTryUnpaywall:
    """Tests for _try_unpaywall method."""

    async def test_returns_best_oa_pdf_url(self, tools):
        resp = _make_mock_response(
            json_data={
                "best_oa_location": {
                    "url_for_pdf": "https://unpaywall.org/pdf/10.1000/test",
                    "url_for_landing_page": "https://publisher.com/article",
                },
                "oa_locations": [],
            }
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_unpaywall("10.1000/test", session, timeout_secs=5.0)
        assert result == "https://unpaywall.org/pdf/10.1000/test"

    async def test_falls_back_to_landing_page(self, tools):
        resp = _make_mock_response(
            json_data={
                "best_oa_location": {
                    "url_for_pdf": None,
                    "url_for_landing_page": "https://publisher.com/article",
                },
                "oa_locations": [],
            }
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_unpaywall("10.1000/test", session, timeout_secs=5.0)
        assert result == "https://publisher.com/article"

    async def test_falls_back_to_oa_locations(self, tools):
        resp = _make_mock_response(
            json_data={
                "best_oa_location": None,
                "oa_locations": [{"url_for_pdf": "https://repo.org/pdf/article.pdf"}],
            }
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_unpaywall("10.1000/test", session, timeout_secs=5.0)
        assert result == "https://repo.org/pdf/article.pdf"

    async def test_prefers_oa_locations_pdf_over_landing_page(self, tools):
        resp = _make_mock_response(
            json_data={
                "best_oa_location": {
                    "url_for_pdf": None,
                    "url_for_landing_page": "https://publisher.com/article",
                },
                "oa_locations": [
                    {"url_for_pdf": "https://repo.org/pdf/article.pdf"},
                ],
            }
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_unpaywall("10.1000/test", session, timeout_secs=5.0)
        assert result == "https://repo.org/pdf/article.pdf"

    @pytest.mark.parametrize(
        "json_data,status",
        [
            (None, 404),
            ({"best_oa_location": None, "oa_locations": []}, 200),
        ],
    )
    async def test_returns_none_when_unavailable(self, tools, json_data, status):
        resp = _make_mock_response(status=status, json_data=json_data)
        session = _make_mock_session(responses=[resp])
        assert (
            await tools._try_unpaywall("10.1000/test", session, timeout_secs=5.0)
            is None
        )


@pytest.mark.asyncio
class TestQueryBiorxiv:
    """Tests for the unified _query_biorxiv method."""

    async def test_details_returns_pdf_url_from_jatsxml(self, tools):
        resp = _make_mock_response(
            json_data={
                "collection": [
                    {
                        "doi": "10.1101/2024.01.01.123456",
                        "jatsxml": "https://www.medrxiv.org/content/10.1101/2024.01.01.123456v1.source.xml",
                    }
                ]
            }
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._query_biorxiv(
            "medrxiv", "10.1101/2024.01.01.123456", "details", session, timeout_secs=5.0
        )
        assert (
            result
            == "https://www.medrxiv.org/content/10.1101/2024.01.01.123456v1.full.pdf"
        )

    async def test_details_falls_back_to_doi(self, tools):
        resp = _make_mock_response(
            json_data={"collection": [{"doi": "10.1101/2024.01.01.123456"}]}
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._query_biorxiv(
            "biorxiv", "10.1101/2024.01.01.123456", "details", session, timeout_secs=5.0
        )
        assert (
            result
            == "https://www.biorxiv.org/content/10.1101/2024.01.01.123456.full.pdf"
        )

    async def test_details_ignores_jatsxml_without_source_xml_suffix(self, tools):
        """Regression: a jatsxml URL that isn't the expected .source.xml form
        must not be returned as-is (it would not be a PDF). We should fall
        through to the DOI-derived .full.pdf URL instead."""
        resp = _make_mock_response(
            json_data={
                "collection": [
                    {
                        "doi": "10.1101/2024.01.01.123456",
                        "jatsxml": "https://www.medrxiv.org/content/10.1101/2024.01.01.123456v1.full.json",
                    }
                ]
            }
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._query_biorxiv(
            "medrxiv", "10.1101/2024.01.01.123456", "details", session, timeout_secs=5.0
        )
        assert (
            result
            == "https://www.medrxiv.org/content/10.1101/2024.01.01.123456.full.pdf"
        )

    async def test_pubs_returns_preprint_pdf(self, tools):
        resp = _make_mock_response(
            json_data={"collection": [{"preprint_doi": "10.1101/2023.06.15.545100"}]}
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._query_biorxiv(
            "medrxiv", "10.1016/j.cell.2024.01.001", "pubs", session, timeout_secs=5.0
        )
        assert (
            result
            == "https://www.medrxiv.org/content/10.1101/2023.06.15.545100.full.pdf"
        )

    @pytest.mark.parametrize(
        "endpoint,json_data",
        [
            ("details", {"collection": []}),
            ("pubs", {"collection": []}),
            ("pubs", {"collection": [{"some_other_field": "value"}]}),
            # Regression: explicit null doi must not build "None" URL
            ("details", {"collection": [{"doi": None}]}),
            ("pubs", {"collection": [{"preprint_doi": None}]}),
        ],
    )
    async def test_returns_none_on_empty_or_missing_data(
        self, tools, endpoint, json_data
    ):
        resp = _make_mock_response(json_data=json_data)
        session = _make_mock_session(responses=[resp])
        result = await tools._query_biorxiv(
            "medrxiv", "10.1101/nothing", endpoint, session, timeout_secs=5.0
        )
        assert result is None

    async def test_preprint_server_routing_preprint_doi(self, tools):
        """_try_preprint_servers uses details endpoint for 10.1101/ DOIs."""
        resp = _make_mock_response(
            json_data={"collection": [{"doi": "10.1101/2024.01.01.123"}]}
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_preprint_servers(
            "10.1101/2024.01.01.123", session, timeout_secs=5.0
        )
        assert result is not None
        assert "10.1101/2024.01.01.123.full.pdf" in result

    async def test_preprint_server_routing_published_doi(self, tools):
        """_try_preprint_servers uses pubs endpoint for non-preprint DOIs."""
        resp = _make_mock_response(json_data={"collection": []})
        session = _make_mock_session(responses=[resp])
        result = await tools._try_preprint_servers(
            "10.1016/j.cell.2024.01.001", session, timeout_secs=5.0
        )
        assert result is None
        assert session.get.call_count == 1


@pytest.mark.asyncio
class TestTryDoiResolution:
    """Tests for _try_doi_resolution method."""

    async def test_returns_url_when_doi_resolves_to_pdf(self, tools):
        resp = _make_mock_response(
            status=200,
            content_type="application/pdf",
            url="https://publisher.com/article/12345.pdf",
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_doi_resolution(
            "10.1000/test", session, timeout_secs=5.0
        )
        assert result == "https://publisher.com/article/12345.pdf"

    async def test_extracts_pdf_from_html_landing_page(self, tools):
        html = '<html><head><meta name="citation_pdf_url" content="https://publisher.com/pdf/12345.pdf"></head></html>'
        resp = _make_mock_response(
            status=200,
            content_type="text/html; charset=utf-8",
            text_data=html,
            url="https://publisher.com/article/12345",
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_doi_resolution(
            "10.1000/test", session, timeout_secs=5.0
        )
        assert result == "https://publisher.com/pdf/12345.pdf"

    @pytest.mark.parametrize(
        "status,content_type,text_data",
        [
            (200, "text/html", "<html><body>No PDF link here</body></html>"),
            (404, "text/html", ""),
        ],
    )
    async def test_returns_none_when_no_pdf(
        self, tools, status, content_type, text_data
    ):
        resp = _make_mock_response(
            status=status,
            content_type=content_type,
            text_data=text_data,
            url="https://publisher.com/article/12345",
        )
        session = _make_mock_session(responses=[resp])
        assert (
            await tools._try_doi_resolution("10.1000/test", session, timeout_secs=5.0)
            is None
        )


@pytest.mark.asyncio
class TestFindArticleUrl:
    """Tests for the _find_article_url fallback chain."""

    def _patch_all_sources(self, tools, return_values=None):
        """Patch all source methods. return_values maps method name to return value."""
        rv = return_values or {}
        sources = [
            "_try_findit",
            "_try_pmc",
            "_try_europe_pmc",
            "_try_unpaywall",
            "_try_preprint_servers",
            "_try_doi_resolution",
        ]
        patches = [
            patch.object(tools, name, new_callable=AsyncMock, return_value=rv.get(name))
            for name in sources
        ]
        return patches

    async def test_returns_first_successful_source(self, tools):
        session = _make_mock_session()
        patches = self._patch_all_sources(
            tools, {"_try_pmc": "https://pmc.ncbi.nlm.nih.gov/article.pdf"}
        )
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            result = await tools._find_article_url(
                "12345", doi="10.1000/test", session=session
            )
        assert result == "https://pmc.ncbi.nlm.nih.gov/article.pdf"

    async def test_returns_none_when_all_fail(self, tools):
        session = _make_mock_session()
        patches = self._patch_all_sources(tools)
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            result = await tools._find_article_url(
                "12345", doi="10.1000/test", session=session
            )
        assert result is None

    async def test_skips_doi_sources_when_no_doi(self, tools):
        session = _make_mock_session()
        patches = self._patch_all_sources(tools)
        with patches[0], patches[1], patches[2], patches[3] as mu, patches[
            4
        ] as mp, patches[5] as md:
            result = await tools._find_article_url("12345", doi=None, session=session)
        mu.assert_not_called()
        mp.assert_not_called()
        md.assert_not_called()
        assert result is None


@pytest.mark.asyncio
class TestFetchTextFromUrl:
    """Tests for _fetch_text_from_url method."""

    async def test_returns_a_plain_text_response(self, tools):
        resp = _make_mock_response(
            text_data="This is a long enough article text that should be returned as content for the test",
            content_type="text/plain",
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._fetch_text_from_url(
            "https://example.com/article.txt", session
        )
        assert "long enough article text" in result

    @pytest.mark.parametrize("content_type", ["text/html; charset=utf-8", "text/plain"])
    async def test_a_web_page_is_not_article_text(self, tools, content_type):
        # What PubMed Central answers a request for a PDF with.
        resp = _make_mock_response(
            text_data="<html><head><title>Preparing to download ...</title></head>"
            "<body><h1>Preparing to download ...</h1></body></html>",
            content_type=content_type,
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._fetch_text_from_url(
            "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1234567/pdf/", session
        )
        assert result == ""

    async def test_returns_empty_string_on_short_text(self, tools):
        resp = _make_mock_response(text_data="short", content_type="text/plain")
        session = _make_mock_session(responses=[resp])
        result = await tools._fetch_text_from_url(
            "https://example.com/article.txt", session
        )
        assert result == ""

    async def test_extracts_text_from_pdf_response(self, tools):
        resp = _make_mock_response(
            content=make_pdf_bytes(["Methods section", "Results section"]),
            content_type="application/pdf",
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._fetch_text_from_url(
            "https://example.com/paper.pdf", session
        )
        assert "Methods section" in result
        assert "Results section" in result

    async def test_pdf_body_over_the_byte_cap_returns_empty(self, tools):
        resp = _make_mock_response(
            content=make_pdf_bytes(["Article body"]),
            content_type="application/pdf",
        )
        session = _make_mock_session(responses=[resp])
        with patch.object(pubmed_tools, "_PDF_MAX_BYTES", 100):
            result = await tools._fetch_text_from_url(
                "https://example.com/paper.pdf", session
            )
        assert result == ""

    async def test_pdf_reading_stops_at_the_page_cap(self, tools):
        resp = _make_mock_response(
            content=make_pdf_bytes(["Page one", "Page two", "Page three"]),
            content_type="application/pdf",
        )
        session = _make_mock_session(responses=[resp])
        with patch.object(pubmed_tools, "_PDF_MAX_PAGES", 2):
            result = await tools._fetch_text_from_url(
                "https://example.com/paper.pdf", session
            )
        assert "Page two" in result
        assert "Page three" not in result

    async def test_pdf_text_stops_at_the_character_cap(self, tools):
        # Pages that share one string of 500,000 letters.
        resp = _make_mock_response(
            content=make_shared_long_string_pdf_bytes(
                page_count=50, string_length=500_000
            ),
            content_type="application/pdf",
        )
        session = _make_mock_session(responses=[resp])
        with patch.object(pubmed_tools, "_PDF_MAX_TEXT_CHARS", 1000):
            result = await tools._fetch_text_from_url(
                "https://example.com/paper.pdf", session
            )
        assert 0 < len(result) <= 1000

    async def test_slow_pdf_parse_returns_empty_at_the_timeout(self, tools):
        # Pages that share one long content stream: far more than half a
        # second of parsing.
        resp = _make_mock_response(
            content=make_shared_stream_pdf_bytes(
                page_count=100, text_operations=50_000
            ),
            content_type="application/pdf",
        )
        session = _make_mock_session(responses=[resp])
        with patch.object(pubmed_tools, "_PDF_READ_TIMEOUT_SECS", 0.5):
            result = await tools._fetch_text_from_url(
                "https://example.com/paper.pdf", session
            )
        assert result == ""


PMC_XML = (
    b"<pmc-articleset><article><body><p>Fewer infections were seen.</p></body>"
    b"</article></pmc-articleset>"
)


@pytest.mark.asyncio
class TestFetchPmcText:
    """Tests for _fetch_pmc_text method."""

    async def test_gives_the_article_text_and_where_the_rest_is(self, tools):
        session = _make_mock_session([_make_mock_response(content=PMC_XML)])
        result = await tools._fetch_pmc_text("1234567", session)
        assert result.startswith("Fewer infections were seen.\n\n")
        assert result.endswith("https://pmc.ncbi.nlm.nih.gov/articles/PMC1234567/")

    async def test_asks_the_api_rather_than_the_pdf_link(self, tools):
        session = _make_mock_session([_make_mock_response(content=PMC_XML)])
        await tools._fetch_pmc_text("1234567", session)
        url = session.get.call_args.args[0]
        assert url.startswith(f"{pubmed_tools._EUTILS_BASE}/efetch.fcgi?")
        assert "db=pmc&id=1234567" in url

    async def test_tries_again_when_the_api_is_busy(self, tools):
        session = _make_mock_session(
            [_make_mock_response(status=429), _make_mock_response(content=PMC_XML)]
        )
        with patch.object(pubmed_tools.asyncio, "sleep", AsyncMock()):
            result = await tools._fetch_pmc_text("1234567", session)
        assert "Fewer infections" in result

    @pytest.mark.parametrize(
        "response",
        [
            {"status": 400},
            {"content": b"<pmc-articleset><article><front/></article></pmc-articleset>"},
        ],
    )
    async def test_gives_nothing_when_there_is_no_text(self, tools, response):
        session = _make_mock_session([_make_mock_response(**response)])
        assert await tools._fetch_pmc_text("1234567", session) == ""

    async def test_gives_nothing_over_the_byte_cap(self, tools):
        session = _make_mock_session([_make_mock_response(content=PMC_XML)])
        with patch.object(pubmed_tools, "_PMC_XML_MAX_BYTES", 10):
            assert await tools._fetch_pmc_text("1234567", session) == ""

    @pytest.mark.parametrize("pmcid", [None, "", "PMC12&db=x", MagicMock()])
    async def test_asks_nothing_without_a_pmc_number(self, tools, pmcid):
        session = _make_mock_session([])
        assert await tools._fetch_pmc_text(pmcid, session) == ""
        session.get.assert_not_called()


@pytest.mark.asyncio
class TestTryFetchPdfToFile:
    """Tests for _try_fetch_pdf_to_file method."""

    async def test_saves_pdf_to_temp_file(self, tools):
        pdf_content = make_pdf_bytes(["Supporting study"])
        resp = _make_mock_response(content=pdf_content, content_type="application/pdf")
        session = _make_mock_session(responses=[resp])
        result = await tools._try_fetch_pdf_to_file(
            "https://example.com/paper.pdf", "test_", session
        )
        assert result is not None
        assert result.endswith(".pdf")
        try:
            with open(result, "rb") as f:
                assert f.read() == pdf_content
        finally:
            os.unlink(result)

    @pytest.mark.parametrize(
        "url,content,content_type,status",
        [
            (
                "https://example.com/article",
                b"<html>not a pdf</html>",
                "text/html",
                200,
            ),
            ("https://example.com/paper.pdf", b"tiny", "application/pdf", 200),
            ("https://example.com/paper.pdf", b"", "application/pdf", 403),
            (
                "https://example.com/paper.pdf",
                b"<html>Error 404</html>" + b"x" * 600,
                "application/pdf",
                200,
            ),
            (
                "https://example.com/paper.pdf",
                b"%PDF-1.4 " + b"x" * 600,
                "application/pdf",
                200,
            ),
        ],
    )
    async def test_returns_none_on_invalid(
        self, tools, url, content, content_type, status
    ):
        resp = _make_mock_response(
            content=content, content_type=content_type, status=status
        )
        session = _make_mock_session(responses=[resp])
        result = await tools._try_fetch_pdf_to_file(url, "test_", session)
        assert result is None

    async def test_returns_none_for_pdf_over_the_page_cap(self, tools):
        resp = _make_mock_response(
            content=make_pdf_bytes(["Page one", "Page two", "Page three"]),
            content_type="application/pdf",
        )
        session = _make_mock_session(responses=[resp])
        with patch.object(pubmed_tools, "_PDF_MAX_PAGES", 2):
            result = await tools._try_fetch_pdf_to_file(
                "https://example.com/paper.pdf", "test_", session
            )
        assert result is None

    async def test_returns_none_for_body_over_the_byte_cap(self, tools):
        resp = _make_mock_response(
            content=make_pdf_bytes(["Supporting study"]),
            content_type="application/pdf",
        )
        session = _make_mock_session(responses=[resp])
        with patch.object(pubmed_tools, "_PDF_MAX_BYTES", 600):
            result = await tools._try_fetch_pdf_to_file(
                "https://example.com/paper.pdf", "test_", session
            )
        assert result is None

    async def test_returns_none_without_reading_a_body_declared_over_the_cap(
        self, tools
    ):
        resp = _make_mock_response(
            content=make_pdf_bytes(["Supporting study"]),
            content_type="application/pdf",
            content_length=10_000_000,
        )
        resp.content.iter_chunked = MagicMock(side_effect=AssertionError("read"))
        session = _make_mock_session(responses=[resp])
        with patch.object(pubmed_tools, "_PDF_MAX_BYTES", 1_000_000):
            result = await tools._try_fetch_pdf_to_file(
                "https://example.com/paper.pdf", "test_", session
            )
        assert result is None
        resp.content.iter_chunked.assert_not_called()


@pytest.mark.asyncio
class TestNetworkErrorHandling:
    """All URL-fetching methods gracefully handle connection errors."""

    @pytest.mark.parametrize(
        "method,args,kwargs,expected",
        [
            ("_try_pmc", ("12345",), {"timeout_secs": 5.0}, None),
            ("_try_europe_pmc", ("12345",), {"timeout_secs": 5.0}, None),
            ("_fetch_text_from_url", ("https://example.com/broken",), {}, ""),
            ("_fetch_pmc_text", ("1234567",), {}, ""),
            ("_try_fetch_pdf_to_file", ("https://example.com/a.pdf", "t_"), {}, None),
        ],
    )
    async def test_returns_gracefully_on_connection_error(
        self, tools, method, args, kwargs, expected
    ):
        session = _make_error_session()
        result = await getattr(tools, method)(*args, session, **kwargs)
        assert result == expected
