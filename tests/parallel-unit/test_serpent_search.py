"""Serpent API searches (ml/serpent_search.py) for the treatment and for the
insurance company with the procedure and with the diagnosis, and their place beside OpenRouter's web
search (ml/web_search_context.py)."""

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from asgiref.sync import async_to_sync
from django.test import TestCase

from fighthealthinsurance.ml import research_judging, serpent_search
from fighthealthinsurance.ml import web_search_context
from fighthealthinsurance.ml.ml_models import WebCitation
from fighthealthinsurance.models import Denial, InsuranceCompany

SUPPORTS = research_judging.Judgment(on_topic=0.9, supports=0.9, undermines=0.1)
OFF_TOPIC = research_judging.Judgment(on_topic=0.1, supports=0.9, undermines=0.0)


@pytest.fixture(autouse=True)
def _key_set_and_not_paused():
    with (
        patch.dict(os.environ, {"APISERPANT_KEY": "sk_test"}),
        patch.object(serpent_search, "_paused_until", float("-inf")),
    ):
        yield


def _payload(*urls):
    return {
        "success": True,
        "results": {
            "organic": [
                {"position": 1, "title": f"Page {u}", "url": u, "snippet": f"On {u}"}
                for u in urls
            ]
        },
    }


def _http(status=200, payload=None, error=None):
    """Patches aiohttp's GET; the mock records the call."""
    response = MagicMock(status=status, json=AsyncMock(return_value=payload))
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=response, side_effect=error)
    context.__aexit__ = AsyncMock(return_value=False)
    return patch.object(aiohttp.ClientSession, "get", return_value=context)


class TestSearch:
    @pytest.mark.asyncio
    async def test_sends_the_query_with_the_key_in_a_header(self):
        with _http(payload=_payload("https://a.org/x")) as get:
            await serpent_search.search("Aetna Lumbar MRI", 5)
        assert get.call_args.args == (serpent_search.SEARCH_URL,)
        assert get.call_args.kwargs["headers"] == {"X-API-Key": "sk_test"}
        assert get.call_args.kwargs["params"]["q"] == "Aetna Lumbar MRI"

    @pytest.mark.asyncio
    async def test_returns_the_organic_results(self):
        with _http(payload=_payload("https://a.org/x", "javascript:alert(1)")):
            (found,) = await serpent_search.search("q", 5)
        assert (found.url, found.page_title, found.excerpt) == (
            "https://a.org/x",
            "Page https://a.org/x",
            "On https://a.org/x",
        )

    def test_html_escapes_are_undone(self):
        (found,) = serpent_search.parse(_payload("https://a.org/x?a=1&amp;b=2"))
        assert found.url == "https://a.org/x?a=1&b=2"
        assert found.page_title == "Page https://a.org/x?a=1&b=2"

    @pytest.mark.parametrize(
        "url",
        [
            "https://a.org/x?id=5&section=2",
            "https://a.org/p?lang=en&region=us&copy=1&not=2&parameter=3",
            "https://a.org/x?a=1&current=2&lt=3",
        ],
    )
    def test_a_url_with_entity_like_parameters_is_left_alone(self, url):
        (found,) = serpent_search.parse(_payload(url))
        assert found.url == url

    @pytest.mark.parametrize(
        "payload", [None, [], {}, {"results": None}, {"results": {"organic": ["x"]}}]
    )
    def test_an_odd_response_is_nothing(self, payload):
        assert serpent_search.parse(payload) == []

    @pytest.mark.asyncio
    async def test_an_error_gives_nothing(self):
        with _http(error=aiohttp.ClientConnectionError("boom")):
            assert await serpent_search.search("q", 5) == []

    @pytest.mark.asyncio
    async def test_a_server_error_does_not_stop_later_searches(self):
        with _http(status=503):
            assert await serpent_search.search("q", 5) == []
        assert serpent_search.available()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [401, 402, 403, 429])
    async def test_a_refusal_stops_later_searches(self, status):
        with _http(status=status) as get:
            await serpent_search.search("q", 5)
            await serpent_search.search("q", 5)
        assert get.call_count == 1

    def test_the_key_can_have_either_name(self):
        env = {"APISERPANT_KEY": "", "SERPENT_API_KEY": "sk_other"}
        with patch.dict(os.environ, env):
            assert serpent_search._api_key() == "sk_other"

    @pytest.mark.asyncio
    async def test_nothing_is_sent_without_a_key(self):
        with patch.dict(os.environ, {"APISERPANT_KEY": ""}), _http() as get:
            assert await serpent_search.search("q", 5) == []
        get.assert_not_called()


# What the live service returned for an AHRQ PDF (2026-12-23).
AHRQ_BOT_CHECK = (
    "JavaScript is disabled. In order to continue, we need to verify that you're "
    "not a robot. This requires JavaScript. Enable JavaScript and then reload the "
    "page."
)
TREATMENT_QUERY = (
    "Lumbar MRI Low back pain clinical guidelines coverage policy medical necessity"
)


def _denial():
    denial = MagicMock(spec=Denial)
    denial.denial_id = 4242
    denial.procedure = "Lumbar MRI"
    denial.diagnosis = "Low back pain"
    denial.use_external = False
    return denial


def _results(*urls):
    return [WebCitation(f"Page {u}", u, f"About {u}") for u in urls]


class TestInsurerSearchCitations:
    @pytest.fixture(autouse=True)
    def _wiring(self):
        self.backend = MagicMock(web_search=AsyncMock(return_value=[]))
        self.judgments: dict = {}

        async def judge(result, *args, **kwargs):
            return self.judgments.get(result.url, SUPPORTS)

        with (
            patch.object(
                web_search_context.ml_router,
                "web_search_backend",
                side_effect=lambda: self.backend,
            ),
            patch.object(
                web_search_context.ml_router,
                "best_internal_model",
                return_value=object(),
            ) as self.judge_model,
            patch.object(
                web_search_context, "_insurer_name", AsyncMock(return_value="Aetna")
            ) as self.insurer,
            patch.object(
                serpent_search, "search", AsyncMock(return_value=[])
            ) as self.search,
            patch.object(
                web_search_context, "judge_result", side_effect=judge
            ) as self.judge,
        ):
            yield

    def _queries(self):
        return {c.args[0] for c in self.search.call_args_list}

    async def _cited(self):
        return await web_search_context.web_search_citations(_denial(), 10)

    @pytest.mark.asyncio
    async def test_searches_the_insurer_with_the_procedure_and_the_diagnosis(self):
        await self._cited()
        assert {"Aetna Lumbar MRI", "Aetna Low back pain"} <= self._queries()

    @pytest.mark.asyncio
    async def test_searches_the_treatment_alone_when_there_is_no_insurer(self):
        """As the Appeal Arena's cases ask it (chooser_tasks)."""
        await web_search_context.judged_web_results("Lumbar MRI", "Low back pain")
        assert self._queries() == {TREATMENT_QUERY}

    @pytest.mark.asyncio
    async def test_works_without_openrouter(self):
        self.backend = None
        self.search.return_value = _results("https://a.org/x")
        assert len(await self._cited()) == 1

    @pytest.mark.asyncio
    async def test_results_judged_off_topic_are_dropped(self):
        self.search.return_value = _results("https://a.org/x")
        self.judgments = {"https://a.org/x": OFF_TOPIC}
        assert await self._cited() == []

    @pytest.mark.asyncio
    async def test_a_bot_check_page_is_left_out_without_being_judged(self):
        self.search.return_value = [
            WebCitation("Untitled", "https://a.org/x", AHRQ_BOT_CHECK)
        ]
        assert await self._cited() == []
        self.judge.assert_not_called()

    @pytest.mark.asyncio
    async def test_bot_check_pages_do_not_use_up_the_judging_slots(self):
        walls = [
            WebCitation("Just a moment...", f"https://a.org/{n}", "")
            for n in range(web_search_context.MAX_JUDGED_WITH_SERPENT)
        ]
        self.search.return_value = walls + _results("https://b.org/real")
        (cited,) = await self._cited()
        assert "https://b.org/real" in cited

    @pytest.mark.asyncio
    async def test_a_page_both_searches_found_is_cited_once(self):
        self.search.return_value = _results("https://a.org/x")
        self.backend.web_search.return_value = _results("https://a.org/x")
        assert len(await self._cited()) == 1

    @pytest.mark.asyncio
    async def test_a_failed_insurer_search_keeps_openrouters_results(self):
        self.insurer.side_effect = RuntimeError("database away")
        self.backend.web_search.return_value = _results("https://b.org/y")
        (cited,) = await self._cited()
        assert "https://b.org/y" in cited

    @pytest.mark.asyncio
    async def test_a_stalled_insurer_query_keeps_the_other_ones_results(self):
        async def search(query, timeout):
            if "Low back pain" in query:
                await asyncio.sleep(timeout)
                return []
            return _results("https://a.org/x")

        self.search.side_effect = search
        found = await asyncio.wait_for(
            web_search_context._insurer_search(
                self.insurer, "Lumbar MRI", "Low back pain", 1.0
            ),
            1.0,
        )
        assert [r.url for r in found] == ["https://a.org/x"]

    @pytest.mark.asyncio
    async def test_a_failed_openrouter_search_keeps_the_insurers_results(self):
        self.search.return_value = _results("https://a.org/x")
        self.backend.web_search.side_effect = RuntimeError("boom")
        (cited,) = await self._cited()
        assert "https://a.org/x" in cited

    @pytest.mark.asyncio
    async def test_no_insurer_search_without_a_matched_insurer(self):
        self.insurer.return_value = None
        await self._cited()
        assert self._queries() == {TREATMENT_QUERY}

    @pytest.mark.asyncio
    async def test_no_search_with_nobody_to_judge(self):
        self.judge_model.return_value = None
        await self._cited()
        self.search.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_insurer_is_not_looked_up_without_a_key(self):
        with patch.dict(os.environ, {"APISERPANT_KEY": ""}):
            await self._cited()
        self.insurer.assert_not_called()


@pytest.mark.parametrize(
    "title, excerpt",
    [
        ("Untitled", AHRQ_BOT_CHECK),
        ("Just a moment...", ""),
        ("Attention Required! | Cloudflare", ""),
        ("Access Denied", "You don't have permission to access this page."),
        ("aetna.com", "Verify you are human by completing the action below."),
        ("Policy", "Please enable JavaScript to view this page."),
        ("Untitled", "Tick the box: I'm not a robot."),
    ],
)
def test_bot_check_pages_are_recognized(title, excerpt):
    page = WebCitation(title, "https://a.org/x", excerpt)
    assert web_search_context._is_bot_check(page)


@pytest.mark.parametrize(
    "title, excerpt",
    [
        ("Robotic Surgery - Clinical Policy", "Robot-assisted prostatectomy is..."),
        ("Access Denied: How Insurers Block MRI", "Patients were refused care."),
        ("Security Check-in for Patients", "Bring your card."),
        ("Lumbar MRI", "A human study verified that the scan is accurate."),
        (
            "Robotic surgery FAQ",
            "Despite its name, the da Vinci system is not a robot; "
            "the surgeon controls every movement.",
        ),
    ],
)
def test_real_pages_are_not_taken_for_bot_checks(title, excerpt):
    page = WebCitation(title, "https://a.org/x", excerpt)
    assert not web_search_context._is_bot_check(page)


def test_interleaving_gives_each_search_its_turn():
    first = _results("https://a.org/1", "https://a.org/2")
    second = _results("https://b.org/1")
    assert [r.url for r in web_search_context._interleave([first, second])] == [
        "https://a.org/1",
        "https://b.org/1",
        "https://a.org/2",
    ]


class TestInsurerName(TestCase):
    """A TestCase, not pytest's django_db: async ORM writes under that are
    made on another thread and outlive the test."""

    def setUp(self):
        self.enterContext(
            patch.object(web_search_context, "INSURER_WAIT_SECONDS", 0.05)
        )
        self.enterContext(
            patch.object(web_search_context, "INSURER_POLL_SECONDS", 0.01)
        )
        self.company = InsuranceCompany.objects.create(name="Serpent Test Health")

    def _denial(self, **fields):
        return Denial.objects.create(denial_text="Denied", hashed_email="x", **fields)

    def test_is_the_matched_companys_name_not_the_typed_text(self):
        denial = self._denial(
            insurance_company="stp, member Jane Doe",
            insurance_company_obj=self.company,
        )
        name = async_to_sync(web_search_context._insurer_name)(denial)
        self.assertEqual(name, "Serpent Test Health")

    def test_typed_text_without_a_match_is_not_used(self):
        denial = self._denial(insurance_company="Jane Doe")
        self.assertIsNone(async_to_sync(web_search_context._insurer_name)(denial))

    def test_waits_for_a_match_made_after_the_search_started(self):
        denial = self._denial()

        async def match_meanwhile(_seconds):
            await Denial.objects.filter(denial_id=denial.denial_id).aupdate(
                insurance_company_obj=self.company
            )

        with patch.object(web_search_context.asyncio, "sleep", match_meanwhile):
            name = async_to_sync(web_search_context._insurer_name)(denial)
        self.assertEqual(name, "Serpent Test Health")
