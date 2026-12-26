"""Calls that must come back within a time limit, however slow the thing they
wait on. They time themselves against the clock, so they run here, one at a
time; the rest of each subject's tests are in tests/parallel.
"""

import asyncio
import threading
import time
from unittest import mock

from asgiref.sync import async_to_sync
from django.test import TestCase

from fighthealthinsurance import models
from tests.parallel import test_mcp_server as on_mcp


class ModelHealthTimeLimitTest(TestCase):
    def test_returns_at_deadline_without_blocking_on_hung_probe(self):
        """A hung model_is_ok() must not stall the call past the deadline.

        Regression for the executor shutdown(wait=True) gap: the call must
        return ~timeout_seconds with the slow backend marked as a timeout,
        not block until the hung probe finishes.
        """
        from fighthealthinsurance.ml.health_status import compute_model_health_details

        release = threading.Event()

        class Slow:
            model = "slow-internal"
            external = False

            def model_is_ok(self):
                # Blocks well past the deadline unless released.
                release.wait(timeout=10)
                return True

        class Fast:
            model = "fast-internal"
            external = False

            def model_is_ok(self):
                return True

        fake_router = mock.MagicMock()
        fake_router.all_models_by_cost = [Slow(), Fast()]
        try:
            with mock.patch("fighthealthinsurance.ml.ml_router.ml_router", fake_router):
                start = time.monotonic()
                details = compute_model_health_details(timeout_seconds=1)
                elapsed = time.monotonic() - start

            # Returned promptly at the deadline, not after the 10s hung probe.
            self.assertLess(elapsed, 5)
            by_name = {d["name"]: d for d in details}
            self.assertTrue(by_name["fast-internal"]["ok"])
            self.assertFalse(by_name["slow-internal"]["ok"])
            self.assertIn("timeout", by_name["slow-internal"]["error"] or "")
        finally:
            # Let the orphaned probe thread finish so it doesn't linger.
            release.set()


class SharedPdfCheckTimeLimitTest(TestCase):
    def test_a_slow_pdf_says_nothing_and_holds_up_nothing(self):
        from fighthealthinsurance import chat_forms

        async def extract(content, pages, chars, timeout):
            if content == b"slow":
                await asyncio.sleep(timeout + 5)
            return [""]

        async def bounded(content, pages, chars, timeout):
            return await asyncio.wait_for(
                extract(content, pages, chars, timeout), timeout
            )

        with mock.patch(
            "fighthealthinsurance.pdf_text.aextract_pdf_page_texts", new=bounded
        ):
            started = time.monotonic()
            found = chat_forms.pdf_text_layers(
                [b"slow", b"%PDF-1.4"], budget_seconds=0.5
            )
        self.assertEqual(found, [None, False])
        self.assertLess(time.monotonic() - started, 3)


class ChatPathToolsTimeLimitTest(TestCase):
    setUp = on_mcp.ChatPathToolsTest.setUp
    _draft = on_mcp.ChatPathToolsTest._draft
    _letters = on_mcp.ChatPathToolsTest._letters

    def test_an_unknown_draft_id_returns_at_once_even_with_a_wait(self):
        started = time.monotonic()
        result = async_to_sync(on_mcp.call)(
            "get_appeal_drafts",
            {"draft_id": "x" * 43, "seen": "not_found", "wait": 40},
            routes=on_mcp.chat_routes(),
        )
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(result.structuredContent["status"], "not_found")
        self.assertEqual(result.structuredContent["next"], "stop_and_tell_the_person")

    def test_a_status_other_than_seen_returns_at_once(self):
        _, draft_id = self._draft(status="reading")
        started = time.monotonic()
        data = async_to_sync(on_mcp.call)(
            "get_appeal_drafts",
            {"draft_id": draft_id, "seen": "waiting_for_agreement", "wait": 40},
            routes=on_mcp.chat_routes(),
        ).structuredContent
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(data["status"], "reading")
        self.assertEqual(data["next"], "check_again")

    def test_a_signal_that_hangs_is_an_error_after_a_short_wait(self):
        from fighthealthinsurance import assistant_drafts

        rows = [("What happened?", "")]
        denial, draft_id = self._draft(status="questions")
        denial.generated_questions = rows
        denial.save(update_fields=["generated_questions"])
        models.AssistantDraft.objects.filter(denial=denial).update(
            questions=assistant_drafts.clean_questions(rows)
        )
        arguments = {
            "draft_id": draft_id,
            "answers": [
                {
                    "name": assistant_drafts.clean_questions(rows)[0]["name"],
                    "value": "x",
                }
            ],
        }

        async def hangs(*args, **kwargs):
            await asyncio.sleep(5)

        with mock.patch(on_mcp.SIGNAL, mock.AsyncMock(side_effect=hangs)), mock.patch(
            "fighthealthinsurance.temporal_client.ASSISTANT_REQUEST_WAIT_SECONDS", 0.05
        ):
            began = time.monotonic()
            failed = async_to_sync(on_mcp.call)(
                "answer_appeal_questions", arguments, routes=on_mcp.chat_routes()
            )
            took = time.monotonic() - began
        self.assertLess(took, 3)
        self.assertTrue(failed.isError)
        self.assertIn("Please try again", on_mcp.text_of(failed))
