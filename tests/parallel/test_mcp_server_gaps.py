"""Gaps in the MCP server's tests (mcp_server.py): the read-only tools'
error paths and reply shapes, the privacy boundary of the pages get_page
will not read, and the chat path's bad input and capacity refusals.

Driven the same way as test_mcp_server.py, through the SDK's own client
over the dispatcher asgi.py mounts, with its helpers.
"""

import json
from unittest import mock

from asgiref.sync import async_to_sync
from django.test import TestCase, override_settings
from django.urls import reverse

from fighthealthinsurance import mcp_server, models
from tests.parallel.test_mcp_server import (
    CHAT_ON,
    SIGNAL,
    SITE,
    call,
    chat_routes,
    django_app,
    mcp_session,
    text_of,
)

# Obviously fake: honours Rebecca Lee Crumpler, the first Black woman to
# earn a medical degree in the United States.
PERSON = "Rebecca Lee Crumpler"
LETTER = (
    f"Dear {PERSON}, Example Health has denied your request for an MRI of "
    "the lower back as not medically necessary."
)


class ExplainDenialReasonShapeTest(TestCase):
    async def test_a_one_character_phrase_is_refused_by_the_schema(self):
        result = await call("explain_denial_reason", {"phrase": "x"})
        self.assertTrue(result.isError)

    async def test_a_phrase_longer_than_eighty_characters_is_refused(self):
        result = await call("explain_denial_reason", {"phrase": "denied " * 20})
        self.assertTrue(result.isError)
        # The refusal never quotes the over-long text back.
        self.assertNotIn("denied " * 12, text_of(result))

    async def test_an_exact_match_links_the_library_and_the_intake(self):
        result = await call("explain_denial_reason", {"phrase": "experimental"})
        data = result.structuredContent
        self.assertEqual(data["url"], f"{SITE}/denial-language/")
        self.assertEqual(data["start_appeal_url"], f"{SITE}/scan")
        self.assertLessEqual(len(data["how_to_counter"]), mcp_server.MAX_LIST_ITEMS)
        self.assertNotIn(data["reason"], data.get("other_matches", []))

    async def test_a_weak_match_offers_at_most_four_candidates(self):
        result = await call("explain_denial_reason", {"phrase": "not covered"})
        data = result.structuredContent
        self.assertFalse(data["exact_match"])
        self.assertLessEqual(len(data["candidates"]), 4)
        for candidate in data["candidates"]:
            with self.subTest(candidate=candidate.get("reason")):
                self.assertLessEqual(set(candidate), {"reason", "what_it_means"})
                self.assertLessEqual(len(candidate.get("what_it_means", "")), 300)


class StateHelpShapeTest(TestCase):
    async def test_every_state_reply_names_the_federal_contact_for_self_funded_plans(
        self,
    ):
        for state in ("CA", "WY", "District of Columbia"):
            with self.subTest(state=state):
                result = await call("get_state_help", {"state": state})
                self.assertFalse(result.isError, text_of(result))
                federal = result.structuredContent["self_funded_employer_plans"]
                self.assertEqual(federal["name"], mcp_server.DOL_EBSA_NAME)
                self.assertEqual(federal["phone"], mcp_server.DOL_EBSA_PHONE)
                self.assertIn("ERISA", federal["note"])

    async def test_a_state_page_slug_is_accepted(self):
        result = await call("get_state_help", {"state": "new-york"})
        self.assertFalse(result.isError, text_of(result))
        self.assertEqual(result.structuredContent["abbreviation"], "NY")

    async def test_extra_spaces_around_a_name_are_ignored(self):
        result = await call("get_state_help", {"state": "  New   Mexico "})
        self.assertFalse(result.isError, text_of(result))
        self.assertEqual(result.structuredContent["abbreviation"], "NM")

    async def test_a_territory_is_an_error_that_says_territories_are_not_covered(
        self,
    ):
        result = await call("get_state_help", {"state": "Guam"})
        self.assertTrue(result.isError)
        self.assertIn("territories are not yet", text_of(result))

    async def test_the_reply_is_general_information_not_legal_advice(self):
        result = await call("get_state_help", {"state": "NY"})
        self.assertIn("not legal advice", result.structuredContent["note"])


class AppealRightsShapeTest(TestCase):
    async def test_without_a_state_it_links_the_coverage_changes_page(self):
        result = await call("get_appeal_rights", {"plan_source": "Employer -- Private"})
        self.assertFalse(result.isError, text_of(result))
        data = result.structuredContent
        self.assertNotIn("state", data)
        self.assertEqual(data["url"], f"{SITE}/coverage-changes")
        self.assertEqual(data["start_appeal_url"], f"{SITE}/scan")

    async def test_with_a_state_it_links_that_states_help_page(self):
        result = await call(
            "get_appeal_rights", {"plan_source": "Employer -- Private", "state": "ny"}
        )
        data = result.structuredContent
        self.assertEqual(data["state"], "New York")
        self.assertEqual(data["url"], f"{SITE}/state-help/new-york/")

    async def test_an_unknown_state_is_an_error(self):
        result = await call(
            "get_appeal_rights", {"plan_source": "Employer -- Private", "state": "ZZ"}
        )
        self.assertTrue(result.isError)
        self.assertIn("Unknown state", text_of(result))

    async def test_the_plan_source_is_required(self):
        result = await call("get_appeal_rights", {"state": "NY"})
        self.assertTrue(result.isError)

    async def test_laws_listed_are_capped_and_each_has_a_source(self):
        result = await call(
            "get_appeal_rights", {"plan_source": "Employer -- Private", "state": "CA"}
        )
        laws = result.structuredContent.get("laws_that_may_help", [])
        self.assertLessEqual(len(laws), mcp_server.MAX_LIST_ITEMS)
        for law in laws:
            with self.subTest(law=law["name"]):
                self.assertTrue(law.get("source_url"))


class AppealChecklistShapeTest(TestCase):
    async def test_with_nothing_given_it_names_no_deadline_state_or_reason(self):
        result = await call("get_appeal_checklist", {})
        self.assertFalse(result.isError, text_of(result))
        data = result.structuredContent
        for absent in ("state_help", "for_this_denial_reason"):
            with self.subTest(absent=absent):
                self.assertNotIn(absent, data)
        self.assertTrue(data["for_the_form"])
        self.assertEqual(data["start"]["url"], f"{SITE}/scan")

    async def test_an_unknown_state_is_an_error(self):
        result = await call("get_appeal_checklist", {"state": "ZZ"})
        self.assertTrue(result.isError)
        self.assertIn("Unknown state", text_of(result))

    async def test_a_state_carries_its_external_review_regulator(self):
        result = await call("get_appeal_checklist", {"state": "NY"})
        state_help = result.structuredContent["state_help"]
        self.assertEqual(state_help["state"], "New York")
        self.assertIn("external_review", state_help)

    async def test_with_prepare_appeal_off_it_offers_only_start_appeal(self):
        with override_settings(MCP_PREPARE_APPEAL_ENABLED=False):
            routes = mcp_server.mcp_asgi_routes(django_app())
        start = (
            await call("get_appeal_checklist", {}, routes=routes)
        ).structuredContent["start"]
        self.assertEqual(set(start), {"url", "how"})

    async def test_a_denial_reason_is_never_repeated_back_on_a_weak_match(self):
        phrase = "zzzz qqqq unmatched reason"
        result = await call("get_appeal_checklist", {"denial_reason": phrase})
        self.assertFalse(result.isError, text_of(result))
        self.assertNotIn(phrase, json.dumps(result.structuredContent))


class InsurerAppealContactsShapeTest(TestCase):
    fixtures = ["plan_source", "insurance_companies"]

    async def test_extra_spaces_in_the_name_are_collapsed(self):
        result = await call("find_insurer_appeal_contacts", {"insurer": "  aetna  "})
        self.assertFalse(result.isError, text_of(result))
        self.assertEqual(result.structuredContent["company"]["name"], "Aetna")

    async def test_a_state_with_no_plans_on_file_says_the_company_contacts_apply(
        self,
    ):
        result = await call(
            "find_insurer_appeal_contacts", {"insurer": "Aetna", "state": "WY"}
        )
        self.assertFalse(result.isError, text_of(result))
        data = result.structuredContent
        self.assertNotIn("plans", data)
        self.assertEqual(
            data["plans_note"],
            "No Wyoming plans on file; the company-wide contacts apply.",
        )

    async def test_an_unknown_state_is_an_error_before_any_lookup(self):
        with mock.patch.object(mcp_server, "_insurer_contacts") as lookup:
            result = await call(
                "find_insurer_appeal_contacts", {"insurer": "Aetna", "state": "ZZ"}
            )
        self.assertTrue(result.isError)
        lookup.assert_not_called()

    async def test_a_name_that_resolves_to_no_company_suggests_close_matches(self):
        # The resolver is fuzzy, so it is told to find nothing; the
        # suggestions still come from the fixture's companies.
        with mock.patch.object(
            mcp_server, "resolve_insurance_company_by_name", return_value=None
        ):
            result = await call("find_insurer_appeal_contacts", {"insurer": "Aetna"})
        self.assertTrue(result.isError)
        self.assertIn("Close matches: ", text_of(result))
        self.assertIn("Aetna", text_of(result))

    async def test_the_reply_links_the_intake_and_keeps_no_found_flag(self):
        result = await call("find_insurer_appeal_contacts", {"insurer": "Aetna"})
        data = result.structuredContent
        self.assertNotIn("found", data)
        self.assertEqual(data["url"], f"{SITE}/scan")
        self.assertIn("denial letter", data["note"])

    async def test_a_one_character_name_is_refused_by_the_schema(self):
        result = await call("find_insurer_appeal_contacts", {"insurer": "A"})
        self.assertTrue(result.isError)


class FinancialHelpShapeTest(TestCase):
    async def test_a_state_alone_is_enough(self):
        result = await call("find_financial_help", {"state": "CA"})
        self.assertFalse(result.isError, text_of(result))
        data = result.structuredContent
        self.assertIn("state_medicaid", data)
        # No drug or condition, so no guide: the general resources page.
        self.assertEqual(data["url"], f"{SITE}/other-resources")

    async def test_an_unknown_state_is_an_error(self):
        result = await call("find_financial_help", {"drug": "insulin", "state": "ZZ"})
        self.assertTrue(result.isError)
        self.assertIn("Unknown state", text_of(result))

    async def test_a_condition_with_a_guide_links_that_guide(self):
        result = await call("find_financial_help", {"condition": "MRI"})
        self.assertFalse(result.isError, text_of(result))
        self.assertEqual(
            result.structuredContent["url"], f"{SITE}/microsite/mri-denial/"
        )

    async def test_a_condition_longer_than_a_keyword_is_refused(self):
        history = "diagnosed in 2019 with a long history of " * 3
        result = await call("find_financial_help", {"condition": history})
        self.assertTrue(result.isError)
        self.assertNotIn(history, text_of(result))

    async def test_each_list_is_capped(self):
        result = await call("find_financial_help", {"condition": "cancer"})
        data = result.structuredContent
        for key in (
            "condition_programs",
            "manufacturer_programs",
            "general_directories",
            "safety_net",
        ):
            with self.subTest(key=key):
                self.assertLessEqual(len(data.get(key, [])), mcp_server.MAX_LIST_ITEMS)


class SearchSiteShapeTest(TestCase):
    async def test_nothing_matching_gives_empty_results_and_a_hint(self):
        result = await call("search_site", {"query": "zzzz qqqq"})
        self.assertFalse(result.isError, text_of(result))
        data = result.structuredContent
        self.assertEqual(data["results"], [])
        self.assertIn("find_treatment_guide", data["hint"])

    async def test_results_are_capped_and_each_is_a_site_link(self):
        result = await call("search_site", {"query": "medicaid"})
        results = result.structuredContent["results"]
        self.assertTrue(results)
        self.assertLessEqual(len(results), mcp_server.MAX_SEARCH_RESULTS)
        for entry in results:
            with self.subTest(title=entry["title"]):
                self.assertLessEqual(set(entry), {"title", "url", "about", "section"})
                self.assertTrue(entry["url"].startswith(SITE + "/"))

    async def test_a_match_carries_no_hint(self):
        result = await call("search_site", {"query": "turning 26"})
        self.assertNotIn("hint", result.structuredContent)

    async def test_a_one_character_query_is_refused(self):
        result = await call("search_site", {"query": "x"})
        self.assertTrue(result.isError)


class GetPageBoundaryTest(TestCase):
    async def test_every_page_where_a_person_enters_their_details_is_refused_unread(
        self,
    ):
        for name in sorted(mcp_server._PERSONAL_START_PAGES):
            path = reverse(name)
            with self.subTest(page=name):
                with mock.patch.object(mcp_server, "_get_in_process") as fetch:
                    result = await call("get_page", {"url": path})
                self.assertTrue(result.isError)
                fetch.assert_not_called()

    async def test_an_unknown_glossary_term_is_an_error(self):
        result = await call("get_page", {"url": "/glossary/no-such-term-here/"})
        self.assertTrue(result.isError)
        self.assertIn("No glossary term", text_of(result))

    async def test_a_glossary_term_lists_related_terms_as_site_links(self):
        result = await call(
            "get_page", {"url": "/glossary/adverse-benefit-determination/"}
        )
        data = result.structuredContent
        self.assertEqual(data["url"], f"{SITE}/glossary/adverse-benefit-determination/")
        for related in data["related"]:
            with self.subTest(term=related["title"]):
                self.assertTrue(related["url"].startswith(f"{SITE}/glossary/"))

    async def test_a_page_the_site_does_not_find_sends_the_person_to_it(self):
        with mock.patch.object(mcp_server, "_get_in_process", return_value=(404, "")):
            result = await call("get_page", {"url": "/about-us"})
        self.assertTrue(result.isError)
        self.assertIn(f"Send the person to {SITE}/about-us", text_of(result))

    async def test_a_page_longer_than_the_limit_is_cut_and_says_so(self):
        long_page = "# Long page\n\n" + "word " * (mcp_server.MAX_PAGE_CHARS // 4)
        with mock.patch.object(
            mcp_server, "_get_in_process", return_value=(200, long_page)
        ):
            result = await call("get_page", {"url": "/about-us"})
        self.assertFalse(result.isError, text_of(result))
        data = result.structuredContent
        self.assertTrue(data["truncated"])
        self.assertEqual(len(data["markdown"]), mcp_server.MAX_PAGE_CHARS)
        self.assertEqual(data["title"], "Long page")

    async def test_a_short_page_is_not_marked_truncated(self):
        with mock.patch.object(
            mcp_server, "_get_in_process", return_value=(200, "# Short\n\nText.\n")
        ):
            result = await call("get_page", {"url": "/about-us"})
        self.assertFalse(result.structuredContent["truncated"])

    async def test_a_url_with_a_query_or_fragment_reads_the_page_itself(self):
        with mock.patch.object(
            mcp_server, "_get_in_process", return_value=(200, "# About\n")
        ) as fetch:
            result = await call("get_page", {"url": "/about-us?utm=x#team"})
        self.assertFalse(result.isError, text_of(result))
        self.assertNotIn("utm", fetch.call_args.args[1])


class StartAppealShapeTest(TestCase):
    async def test_it_offers_the_explain_and_chat_pages_as_other_ways(self):
        data = (await call("start_appeal", {})).structuredContent
        self.assertEqual(
            [(w["title"], w["url"]) for w in data["other_ways_to_start"]],
            [
                ("Explain my denial", f"{SITE}{reverse('explain_denial')}"),
                ("Chat", f"{SITE}{reverse('chat')}"),
            ],
        )

    async def test_with_prepare_appeal_off_its_privacy_names_neither_letter_tool(
        self,
    ):
        with override_settings(MCP_PREPARE_APPEAL_ENABLED=False):
            routes = mcp_server.mcp_asgi_routes(django_app())
        privacy = (await call("start_appeal", {}, routes=routes)).structuredContent[
            "privacy"
        ]
        self.assertNotIn("prepare_appeal", privacy)
        self.assertNotIn("draft_appeal_in_chat", privacy)
        self.assertIn("uploads or pastes it at the link", privacy)

    async def test_a_topic_in_capitals_is_refused_by_the_slug_pattern(self):
        result = await call("start_appeal", {"topic": "MRI-DENIAL"})
        self.assertTrue(result.isError)


class ChatPathRefusalsTest(TestCase):
    """draft_appeal_in_chat, get_appeal_drafts and answer_appeal_questions on
    input that does not fit, ids that name nothing and the link caps."""

    def setUp(self):
        self.enterContext(override_settings(**CHAT_ON))
        mcp_server._WAITING_ON.clear()
        self.addCleanup(mcp_server._WAITING_ON.clear)

    def _call(self, tool, arguments):
        return async_to_sync(call)(tool, arguments, routes=chat_routes())

    def test_a_too_short_letter_makes_no_draft_and_no_link(self):
        result = self._call("draft_appeal_in_chat", {"letter_text": "denied"})
        self.assertTrue(result.isError)
        self.assertIn(mcp_server.LETTER_TOO_SHORT, text_of(result))
        self.assertFalse(models.AssistantDraft.objects.exists())
        self.assertFalse(models.AssistantHandoff.objects.exists())

    def test_a_procedure_on_two_lines_makes_no_draft(self):
        result = self._call(
            "draft_appeal_in_chat",
            {"letter_text": LETTER, "procedure": "MRI\nlower back"},
        )
        self.assertTrue(result.isError)
        self.assertIn("procedure must be one line", text_of(result))
        self.assertFalse(models.AssistantDraft.objects.exists())

    def test_a_refusal_never_quotes_the_letter(self):
        result = self._call(
            "draft_appeal_in_chat", {"letter_text": LETTER, "condition": "a\nb"}
        )
        self.assertTrue(result.isError)
        self.assertNotIn(PERSON, text_of(result))

    @override_settings(MCP_PREPARE_APPEAL_MAX_LIVE=1)
    def test_at_the_live_link_cap_it_points_to_start_appeal_and_keeps_one_draft(
        self,
    ):
        first = self._call("draft_appeal_in_chat", {"letter_text": LETTER})
        self.assertFalse(first.isError, text_of(first))
        refused = self._call("draft_appeal_in_chat", {"letter_text": LETTER})
        self.assertTrue(refused.isError)
        self.assertIn(mcp_server.AT_CAPACITY, text_of(refused))
        self.assertNotIn(PERSON, text_of(refused))
        self.assertEqual(models.AssistantDraft.objects.count(), 1)

    def test_the_draft_keeps_no_copy_of_the_letter_or_the_short_fields(self):
        result = self._call(
            "draft_appeal_in_chat",
            {"letter_text": LETTER, "procedure": "MRI", "condition": "sciatica"},
        )
        self.assertFalse(result.isError, text_of(result))
        draft = models.AssistantDraft.objects.get()
        self.assertIsNone(draft.denial)
        self.assertEqual((draft.procedure, draft.condition), ("", ""))
        self.assertFalse(models.Denial.objects.exists())

    def test_an_unknown_draft_id_is_not_found_and_never_waits(self):
        with mock.patch.object(mcp_server.asyncio, "sleep") as sleep:
            result = self._call(
                "get_appeal_drafts",
                {"draft_id": "x" * 43, "seen": "not_found", "wait": 40},
            )
        self.assertFalse(result.isError, text_of(result))
        self.assertEqual(result.structuredContent["status"], "not_found")
        self.assertEqual(result.structuredContent["next"], "stop_and_tell_the_person")
        sleep.assert_not_called()

    def test_a_wait_past_the_limit_is_refused(self):
        result = self._call(
            "get_appeal_drafts",
            {"draft_id": "x" * 43, "wait": mcp_server.MAX_DRAFT_WAIT_SECONDS + 1},
        )
        self.assertTrue(result.isError)

    def test_a_negative_wait_is_refused(self):
        result = self._call("get_appeal_drafts", {"draft_id": "x" * 43, "wait": -1})
        self.assertTrue(result.isError)

    def test_a_draft_id_longer_than_64_characters_is_refused(self):
        result = self._call("get_appeal_drafts", {"draft_id": "x" * 65})
        self.assertTrue(result.isError)

    def test_answers_for_an_unknown_draft_are_not_found_and_signal_nothing(self):
        with mock.patch(SIGNAL, mock.AsyncMock()) as signal:
            result = self._call(
                "answer_appeal_questions",
                {"draft_id": "x" * 43, "answers": [{"name": "q_1", "value": "x"}]},
            )
        self.assertFalse(result.isError, text_of(result))
        self.assertEqual(result.structuredContent["status"], "not_found")
        signal.assert_not_awaited()

    def test_more_answers_than_the_limit_are_refused(self):
        from fighthealthinsurance import assistant_drafts

        answers = [
            {"name": f"q_{i}", "value": "x"}
            for i in range(assistant_drafts.MAX_ANSWERS + 1)
        ]
        with mock.patch(SIGNAL, mock.AsyncMock()) as signal:
            result = self._call(
                "answer_appeal_questions", {"draft_id": "x" * 43, "answers": answers}
            )
        self.assertTrue(result.isError)
        signal.assert_not_awaited()

    def test_an_answer_with_an_undeclared_field_is_refused(self):
        result = self._call(
            "answer_appeal_questions",
            {
                "draft_id": "x" * 43,
                "answers": [{"name": "q_1", "value": "x", "member_id": "W123"}],
            },
        )
        self.assertTrue(result.isError)
        self.assertNotIn("W123", text_of(result))


class ChatPathOffTest(TestCase):
    async def test_calling_a_chat_tool_that_is_not_listed_is_an_error(self):
        async with mcp_session() as session:
            result = await session.call_tool(
                "draft_appeal_in_chat", {"letter_text": LETTER}
            )
        self.assertTrue(result.isError)
        self.assertFalse(await models.AssistantDraft.objects.aexists())
        self.assertNotIn(PERSON, text_of(result))
