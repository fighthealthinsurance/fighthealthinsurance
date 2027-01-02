"""Tests for the USPSTF Prevention TaskForce API client."""

import json
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.test import TestCase

from fighthealthinsurance.models import USPSTFRecommendation
from fighthealthinsurance.uspstf_api import (
    FALLBACK_RECOMMENDATIONS,
    USPSTF_APPEAL_CONTEXT_HEADER,
    USPSTFClient,
    USPSTFKeyError,
    _coerce_record,
    _extract_records,
    _normalize_grade,
    cache_status,
    find_recommendations_for_codes,
    format_recommendation,
    get_uspstf_context_for_denial,
    get_uspstf_info,
    search_recommendations,
)


class NormalizeGradeTests(TestCase):
    def test_returns_empty_for_none(self):
        self.assertEqual(_normalize_grade(None), "")

    def test_returns_empty_for_unrecognized(self):
        self.assertEqual(_normalize_grade("zzz"), "")

    def test_strips_grade_prefix(self):
        self.assertEqual(_normalize_grade("Grade A"), "A")
        self.assertEqual(_normalize_grade("grade B"), "B")

    def test_handles_insufficient_evidence(self):
        self.assertEqual(_normalize_grade("I (Insufficient)"), "I")

    def test_passes_through_letter(self):
        for letter in ("A", "B", "C", "D", "I"):
            self.assertEqual(_normalize_grade(letter), letter)
            self.assertEqual(_normalize_grade(letter.lower()), letter)


class CoerceRecordTests(TestCase):
    def test_coerces_short_form(self):
        raw = {
            "id": "x1",
            "title": "Some Screening",
            "grade": "A",
            "shortDesc": "Short text.",
        }
        record = _coerce_record(raw)
        self.assertEqual(record["id"], "x1")
        self.assertEqual(record["title"], "Some Screening")
        self.assertEqual(record["grade"], "A")
        self.assertEqual(record["short_description"], "Short text.")

    def test_derives_id_from_title_when_missing(self):
        raw = {"title": "Lung Cancer: Screening", "grade": "B"}
        record = _coerce_record(raw)
        self.assertTrue(record["id"])
        self.assertNotIn(":", record["id"])
        self.assertEqual(record["grade"], "B")

    def test_handles_missing_fields(self):
        record = _coerce_record({})
        self.assertEqual(record["title"], "")
        self.assertEqual(record["grade"], "")
        self.assertEqual(record["status"], "current")


class ExtractRecordsTests(TestCase):
    def test_extracts_from_top_level_list(self):
        payload = [{"id": "a", "title": "A", "grade": "A"}]
        records = _extract_records(payload)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["id"], "a")

    def test_extracts_from_specifications_key(self):
        payload = {"specifications": [{"id": "b", "title": "B", "grade": "B"}]}
        records = _extract_records(payload)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["grade"], "B")

    def test_extracts_from_recommendations_key(self):
        payload = {"recommendations": [{"id": "c", "title": "C", "grade": "C"}]}
        records = _extract_records(payload)
        self.assertEqual(records[0]["grade"], "C")

    def test_returns_empty_for_unknown_shape(self):
        self.assertEqual(_extract_records("not a payload"), [])
        self.assertEqual(_extract_records({"unrelated": 1}), [])


class SearchRecommendationsTests(TestCase):
    """The cache should be auto-seeded from the bundled fallback dataset."""

    def test_grade_a_filter_returns_only_a(self):
        results = search_recommendations(grade="A", limit=10)
        self.assertGreater(len(results), 0)
        for rec in results:
            self.assertEqual(rec["grade"], "A")

    def test_query_filters_results(self):
        results = search_recommendations(query="colorectal", limit=5)
        self.assertGreater(len(results), 0)
        joined = " ".join(r["title"].lower() for r in results)
        self.assertIn("colorectal", joined)

    def test_no_matches_returns_empty(self):
        results = search_recommendations(query="xyz_no_such_topic_12345", limit=5)
        self.assertEqual(results, [])

    def test_limit_capped_to_25(self):
        results = search_recommendations(query="", limit=999)
        self.assertLessEqual(len(results), 25)

    def test_results_sorted_a_before_b(self):
        results = search_recommendations(query="", limit=20)
        grade_indices = {"A": 0, "B": 1, "C": 2, "D": 3, "I": 4, "": 5}
        last_index = -1
        for rec in results:
            current = grade_indices.get(rec["grade"], 99)
            self.assertGreaterEqual(current, last_index)
            last_index = current


class FormatRecommendationTests(TestCase):
    def test_includes_title_and_grade(self):
        rec = {"title": "Foo", "grade": "A"}
        formatted = format_recommendation(rec)
        self.assertIn("Foo", formatted)
        self.assertIn("Grade A", formatted)

    def test_includes_url_when_present(self):
        rec = {"title": "Foo", "grade": "B", "url": "https://example.com/x"}
        formatted = format_recommendation(rec)
        self.assertIn("https://example.com/x", formatted)


class GetUSPSTFInfoTests(TestCase):
    def test_returns_intro_with_results(self):
        result = get_uspstf_info({"query": "colorectal", "limit": 1})
        self.assertIn("USPSTF", result)
        self.assertIn("ACA", result)
        self.assertIn("Colorectal", result)

    def test_no_results_message(self):
        result = get_uspstf_info({"query": "xyz_no_match_zzzz", "limit": 1})
        self.assertIn("No USPSTF recommendations found", result)


class FindRecommendationsForCodesTests(TestCase):
    def test_colorectal_screening_code(self):
        recs = find_recommendations_for_codes(["Z12.11"], limit=2)
        self.assertGreater(len(recs), 0)
        self.assertTrue(any("colorectal" in (r["title"] or "").lower() for r in recs))

    def test_dotless_icd10_code_matches(self):
        """ICD-10 codes can appear without dots (e.g. 'Z1211'); they must match
        the same recommendations as the dotted form."""
        with_dot = find_recommendations_for_codes(["Z12.11"], limit=2)
        without_dot = find_recommendations_for_codes(["Z1211"], limit=2)
        self.assertEqual(
            [r["id"] for r in with_dot],
            [r["id"] for r in without_dot],
        )
        self.assertGreater(len(without_dot), 0)

    def test_z12_2_maps_to_lung_not_colorectal(self):
        """ICD-10 Z12.2 is screening for respiratory organs (lung)."""
        recs = find_recommendations_for_codes(["Z12.2"], limit=3)
        self.assertGreater(len(recs), 0)
        titles = " ".join((r["title"] or "").lower() for r in recs)
        self.assertIn("lung", titles)
        self.assertNotIn("colorectal", titles)

    def test_breast_cancer_code(self):
        recs = find_recommendations_for_codes(["77067"], limit=2)
        self.assertGreater(len(recs), 0)
        self.assertTrue(any("breast" in (r["title"] or "").lower() for r in recs))

    def test_unknown_code_returns_empty(self):
        recs = find_recommendations_for_codes(["xyzzyzzzz"], limit=2)
        self.assertEqual(recs, [])

    def test_empty_input_returns_empty(self):
        self.assertEqual(find_recommendations_for_codes([], limit=2), [])

    def test_default_filters_to_a_b_grades(self):
        """A/B-only is the default — C-graded matches should be excluded."""
        from fighthealthinsurance.models import USPSTFRecommendation

        # Seed the bundled fallback first so the cache contains an A-graded
        # colorectal record. Without this, ``_ensure_cache_loaded`` would
        # no-op once the C-grade row below is inserted, leaving the cache
        # with only a C-grade record — the A/B filter would then return an
        # empty list and the per-row grade assertion would pass vacuously.
        search_recommendations(limit=1)

        # Inject a C-graded record whose topic would match a colorectal lookup.
        USPSTFRecommendation.objects.update_or_create(
            uspstf_id="test-c-grade-colorectal",
            defaults={
                "title": "Test C Colorectal Topic",
                "grade": "C",
                "status": "current",
                "topic": "Colorectal",
                "short_description": "Test record for colorectal screening (C grade).",
            },
        )
        recs = find_recommendations_for_codes(["Z12.11"], limit=10)
        self.assertGreater(
            len(recs),
            0,
            "Expected at least one A/B-graded match so the grade assertion "
            "below is not vacuous.",
        )
        self.assertNotIn("test-c-grade-colorectal", [r["id"] for r in recs])
        for rec in recs:
            self.assertIn(rec["grade"], ("A", "B"))

    def test_grades_override_returns_other_grades(self):
        """Passing grades=() disables the A/B filter."""
        from fighthealthinsurance.models import USPSTFRecommendation

        USPSTFRecommendation.objects.update_or_create(
            uspstf_id="test-c-grade-colorectal",
            defaults={
                "title": "Test C Colorectal Topic",
                "grade": "C",
                "status": "current",
                "topic": "Colorectal",
                "short_description": "Test record for colorectal screening (C grade).",
            },
        )
        ids = [
            r["id"]
            for r in find_recommendations_for_codes(["Z12.11"], limit=10, grades=())
        ]
        self.assertIn("test-c-grade-colorectal", ids)

    def test_returns_matches_beyond_25_row_pool(self):
        """The lookup must not be capped at 25 recommendations from the cache."""
        from fighthealthinsurance.models import USPSTFRecommendation

        # Seed the bundled fallback first, then pad the cache with > 25
        # unrelated records. Without seeding first, _ensure_cache_loaded()
        # would no-op (cache already has the pads) and the colorectal
        # fallback record would never be loaded.
        search_recommendations(limit=1)
        for i in range(30):
            USPSTFRecommendation.objects.update_or_create(
                uspstf_id=f"pad-{i:02d}",
                defaults={
                    "title": f"Padding {i:02d}",
                    "grade": "A",
                    "status": "current",
                    "topic": "PaddingTopic",
                    "short_description": "Padding record (no relation to any code).",
                },
            )
        self.assertGreater(USPSTFRecommendation.objects.count(), 25)
        recs = find_recommendations_for_codes(["Z12.11"], limit=3)
        self.assertTrue(
            any("colorectal" in (r["title"] or "").lower() for r in recs),
            f"Colorectal recommendation missing from result: {[r['id'] for r in recs]}",
        )


class CacheSeedingTests(TestCase):
    def test_seed_populates_cache_from_fallback(self):
        USPSTFRecommendation.objects.all().delete()
        results = search_recommendations(grade="A", limit=10)
        self.assertGreater(len(results), 0)
        self.assertGreater(USPSTFRecommendation.objects.count(), 0)
        # All bundled records should be present.
        self.assertEqual(
            USPSTFRecommendation.objects.count(),
            len(FALLBACK_RECOMMENDATIONS),
        )


class SyncRecommendationsTests(TestCase):
    """USPSTFClient.sync_recommendations should fall back when API returns empty."""

    def test_sync_uses_fallback_when_api_empty(self):
        from fighthealthinsurance.uspstf_api import USPSTFClient

        async def empty_fetch(self):
            return []

        with patch.object(USPSTFClient, "fetch_all_recommendations", empty_fetch):
            client = USPSTFClient(api_url="http://invalid.local/api/json")
            count = async_to_sync(client.sync_recommendations)()

        self.assertEqual(count, len(FALLBACK_RECOMMENDATIONS))
        self.assertGreater(USPSTFRecommendation.objects.count(), 0)


def _live_payload(count=12):
    """The documented response: specifics joined to generals by ``general``."""
    return {
        "specificRecommendations": [
            {
                "id": n,
                "title": f"<b>Breast Cancer: Screening</b> {n}",
                "grade": "B",
                "sex": "women",
                "ageRange": [40, 74],
                "text": "<p>Biennial screening&nbsp;mammography.</p>",
                "rationale": "specific rationale",
                "riskName": "",
                "general": "7",
            }
            for n in range(1, count + 1)
        ],
        "generalRecommendations": {
            "7": {
                "title": "Breast Cancer: Screening",
                "topic": "Breast Cancer",
                "topicYear": 2024,
                "uspstfAlias": "breast-cancer-screening",
                "rationale": "<p>general rationale</p>",
                "clinical": "<p>"
                + "Mentions HIV once. "
                + "Long text. " * 400
                + "</p>",
                "categories": [3],
            }
        },
        "categories": {"3": {"name": "Cancer"}},
    }


# What the API answers without an accepted key (seen 2027-01-02, HTTP 202).
_KEY_WARNING = {
    "apiKeyWarning": "! USPSTF recommendations data requires an API key.",
    "specificRecommendations": [
        {"id": 1, "title": "! requires an API key", "grade": "A", "general": "1"}
    ],
    "generalRecommendations": {"1": {"title": "! requires an API key"}},
}


class _FakeSession:
    """Stands in for aiohttp.ClientSession, answering every GET alike."""

    requests: list = []
    status = 202
    body = ""
    error = None

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    def get(self, url, params=None):
        type(self).requests.append((url, params))
        if self.error:
            raise self.error
        return self

    async def json(self, content_type=None):
        return json.loads(self.body)


def _answering(payload=None, status=202, error=None):
    fake = type(
        "Fake",
        (_FakeSession,),
        {
            "requests": [],
            "status": status,
            "body": json.dumps(payload),
            "error": error,
        },
    )
    return fake, patch("fighthealthinsurance.uspstf_api.aiohttp.ClientSession", fake)


class LiveApiTests(TestCase):
    """The client against the API's real response shapes."""

    def _sync(self, payload=None, key="k3y", **answer):
        fake, patched = _answering(payload, **answer)
        client = USPSTFClient(api_url="http://uspstf.invalid/api/json", api_key=key)
        with patched:
            stored = async_to_sync(client.sync_recommendations)()
        return stored, client, fake

    def test_sync_joins_the_general_recommendation(self):
        stored, client, fake = self._sync(_live_payload())
        self.assertEqual((stored, client.error), (12, None))
        self.assertEqual(fake.requests[0][1], {"key": "k3y"})
        row = USPSTFRecommendation.objects.get(uspstf_id="1")
        self.assertEqual(
            (row.title, row.grade, row.topic, row.population, row.short_description),
            (
                "Breast Cancer: Screening 1",
                "B",
                "Breast Cancer, Cancer",
                "Women, ages 40 to 74",
                "Biennial screening mammography.",
            ),
        )
        self.assertEqual(
            (row.rationale, row.date_issued), ("general rationale", "2024")
        )
        self.assertTrue(row.url.endswith("/recommendation/breast-cancer-screening"))

    def test_sync_drops_the_bundled_list(self):
        search_recommendations()
        self._sync(_live_payload())
        status = cache_status()
        self.assertEqual((status.live, status.bundled), (12, 0))

    def test_the_key_warning_is_never_stored(self):
        _, client, _ = self._sync(_KEY_WARNING)
        self.assertIsInstance(client.error, USPSTFKeyError)
        self.assertFalse(
            USPSTFRecommendation.objects.filter(title__contains="API key").exists()
        )

    def test_without_a_key_nothing_is_requested(self):
        _, client, fake = self._sync(_live_payload(), key="")
        self.assertIsInstance(client.error, USPSTFKeyError)
        self.assertEqual(fake.requests, [])

    def test_a_failed_sync_keeps_the_last_one(self):
        self._sync(_live_payload())
        for answer in (
            {"payload": _KEY_WARNING},
            {"payload": {}, "status": 500},
            {"payload": _live_payload(2)},
        ):
            with self.subTest(answer=str(answer)[:40]):
                stored, client, _ = self._sync(**answer)
                self.assertEqual(stored, 0)
                self.assertIsNotNone(client.error)
                self.assertEqual(cache_status().live, 12)
                self.assertEqual(cache_status().bundled, 0)

    def test_an_error_never_quotes_the_key(self):
        error = RuntimeError("GET http://uspstf.invalid/api/json?key=k3y failed")
        _, client, _ = self._sync(error=error)
        self.assertNotIn("k3y", str(client.error))

    def test_long_texts_are_cut_for_the_prompt(self):
        self._sync(_live_payload())
        (rec,) = search_recommendations(query="breast", limit=1)
        self.assertLess(len(format_recommendation(rec)), 1500)

    def test_a_code_does_not_match_on_a_passing_mention(self):
        self._sync(_live_payload())
        self.assertEqual(find_recommendations_for_codes(["Z11.4"]), [])
        self.assertTrue(find_recommendations_for_codes(["Z12.31"]))


class _StubDenial:
    """Minimal duck-typed stand-in for a Denial used in helper tests."""

    def __init__(self, **kwargs):
        # Default every field the helper inspects to None so tests only
        # populate the ones they care about.
        for field in (
            "denial_text",
            "procedure",
            "diagnosis",
            "candidate_procedure",
            "verified_procedure",
            "candidate_diagnosis",
            "verified_diagnosis",
        ):
            setattr(self, field, None)
        for k, v in kwargs.items():
            setattr(self, k, v)


class GetUSPSTFContextForDenialTests(TestCase):
    """``get_uspstf_context_for_denial`` is the appeal-flow entry point."""

    def test_returns_empty_when_no_text_fields(self):
        self.assertEqual(get_uspstf_context_for_denial(_StubDenial()), "")

    def test_returns_empty_when_no_codes_in_text(self):
        denial = _StubDenial(denial_text="generic denial with no codes whatsoever")
        self.assertEqual(get_uspstf_context_for_denial(denial), "")

    def test_returns_context_for_screening_colonoscopy_cpt(self):
        """A CPT for screening colonoscopy should pull in the colorectal rec."""
        denial = _StubDenial(
            denial_text="Claim for CPT 45378 denied as not medically necessary."
        )
        result = get_uspstf_context_for_denial(denial)
        self.assertIn(USPSTF_APPEAL_CONTEXT_HEADER, result)
        self.assertIn("colorectal", result.lower())

    def test_returns_context_for_icd10_screening_diagnosis(self):
        """A dotted ICD-10 screening code in the diagnosis field also triggers."""
        denial = _StubDenial(
            denial_text="Routine screening claim denied.",
            diagnosis="Z12.11",
        )
        result = get_uspstf_context_for_denial(denial)
        self.assertIn(USPSTF_APPEAL_CONTEXT_HEADER, result)
        self.assertIn("colorectal", result.lower())

    def test_returns_empty_when_code_unrelated_to_preventive_services(self):
        """A non-preventive procedure code yields no USPSTF context."""
        denial = _StubDenial(denial_text="CPT 27447 (knee arthroplasty) denied.")
        self.assertEqual(get_uspstf_context_for_denial(denial), "")


class MakeOpenPromptIncludesUSPSTFContextTests(TestCase):
    """Verify the appeal-generation prompt picks up uspstf_context.

    Mirrors the PA-context coverage in test_pa_requirements.py — the
    parallel case for the preventive-services lookup.
    """

    def test_make_open_prompt_includes_uspstf_context_block(self):
        from fighthealthinsurance.generate_appeal import AppealGenerator

        generator = AppealGenerator()
        prompt = generator.make_open_prompt(
            denial_text="Insurer denied screening colonoscopy.",
            procedure="Screening colonoscopy",
            diagnosis="Z12.11",
            insurance_company="ExamplePayer",
            uspstf_context=(
                f"{USPSTF_APPEAL_CONTEXT_HEADER}\n\n"
                "Colorectal Cancer: Screening (Grade A)"
            ),
        )
        self.assertIsNotNone(prompt)
        assert prompt is not None
        self.assertIn("USPSTF preventive-service recommendations", prompt)
        self.assertIn("Colorectal Cancer: Screening (Grade A)", prompt)

    def test_make_open_prompt_omits_uspstf_block_when_empty(self):
        from fighthealthinsurance.generate_appeal import AppealGenerator

        generator = AppealGenerator()
        prompt = generator.make_open_prompt(
            denial_text="Insurer denied screening colonoscopy.",
            insurance_company="ExamplePayer",
            uspstf_context="",
        )
        self.assertIsNotNone(prompt)
        assert prompt is not None
        self.assertNotIn("USPSTF preventive-service recommendations", prompt)
