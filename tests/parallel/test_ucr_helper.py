"""Tests for UCREnrichmentHelper.

Covers:
- Procedure-code regex extraction (free-text only — no Denial.procedure_code).
- Geographic area resolution fallback (ZIP3 -> state -> national).
- Source-priority dedup when multiple sources match.
- Hash-unchanged short-circuit (no UCRLookup insert when nothing changed).
- prune_lookups preserves Denial.latest_ucr_lookup regardless of age.
- is_under_reimbursement_claim regex gate.
- dispatch_ucr_refresh attaching to the running actor from a web request.
"""

import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from fighthealthinsurance.models import (
    AppealOutcome,
    Denial,
    UCRGeographicArea,
    UCRLookup,
    UCRRate,
)
from fighthealthinsurance.ucr_constants import (
    UCR_CONTEXT_HASH_KEY,
    UCRAreaKind,
    UCRSource,
)
from fighthealthinsurance.ucr_helper import (
    RateRow,
    UCREnrichmentHelper,
    dispatch_ucr_refresh,
    is_under_reimbursement_claim,
)
from fighthealthinsurance.ucr_refresh_actor_ref import (
    UCRRefreshActorRef,
    ucr_refresh_actor_ref,
)


def _make_rate(area, *, percentile, amount_cents, source=UCRSource.MEDICARE_PFS):
    return UCRRate.objects.create(
        procedure_code="99213",
        geographic_area=area,
        percentile=percentile,
        amount_cents=amount_cents,
        source=source,
        effective_date=datetime.date(2026, 1, 1),
    )


class ProcedureCodeExtractionTests(TestCase):
    def test_extracts_from_procedure_field(self):
        denial = Denial(procedure="Office visit CPT 99213")
        self.assertEqual(UCREnrichmentHelper.resolve_procedure_code(denial), "99213")

    def test_hcpcs_alpha_prefix(self):
        denial = Denial(procedure="J3490 unclassified drug")
        self.assertEqual(UCREnrichmentHelper.resolve_procedure_code(denial), "J3490")

    def test_falls_back_to_denial_text(self):
        denial = Denial(procedure="", denial_text="Per CPT 99213, this claim...")
        self.assertEqual(UCREnrichmentHelper.resolve_procedure_code(denial), "99213")

    def test_no_match_returns_empty(self):
        denial = Denial(procedure="No structured code here")
        self.assertEqual(UCREnrichmentHelper.resolve_procedure_code(denial), "")

    def test_verified_procedure_preferred_over_free_text(self):
        denial = Denial(
            verified_procedure="Primary denied code 99213; secondary 99354",
            procedure="Procedure mentions 99354 first then 99213",
            denial_text="Allowed amount for 99354.",
        )
        self.assertEqual(UCREnrichmentHelper.resolve_procedure_code(denial), "99213")

    def test_uses_textual_order_not_lexical_order(self):
        denial = Denial(procedure="Service billed under 99213 and then 90837")
        # Lexical order would prefer 90837, but textual order should prefer 99213.
        self.assertEqual(UCREnrichmentHelper.resolve_procedure_code(denial), "99213")

    def test_procedure_text_preferred_before_denial_text(self):
        denial = Denial(
            procedure="Service code 99213 documented.",
            denial_text="Denied as billed under 90837.",
        )
        self.assertEqual(UCREnrichmentHelper.resolve_procedure_code(denial), "99213")


class AreaResolutionTests(TestCase):
    def test_zip3_preferred(self):
        zip3 = UCRGeographicArea.objects.create(kind=UCRAreaKind.ZIP3, code="941")
        UCRGeographicArea.objects.create(kind=UCRAreaKind.STATE, code="CA")
        denial = Denial(service_zip="94110", your_state="CA")
        self.assertEqual(UCREnrichmentHelper.resolve_geographic_area(denial), zip3)

    def test_state_fallback(self):
        state = UCRGeographicArea.objects.create(kind=UCRAreaKind.STATE, code="CA")
        denial = Denial(service_zip="", your_state="ca")  # case-insensitive
        self.assertEqual(UCREnrichmentHelper.resolve_geographic_area(denial), state)

    def test_national_last_resort(self):
        natl = UCRGeographicArea.objects.create(kind=UCRAreaKind.NATIONAL, code="us")
        denial = Denial(service_zip="", your_state="")
        self.assertEqual(UCREnrichmentHelper.resolve_geographic_area(denial), natl)

    def test_no_areas_returns_none(self):
        denial = Denial(service_zip="94110", your_state="CA")
        self.assertIsNone(UCREnrichmentHelper.resolve_geographic_area(denial))


class NarrativeContentTests(TestCase):
    def setUp(self):
        self.area = UCRGeographicArea.objects.create(kind=UCRAreaKind.ZIP3, code="941")

    def test_narrative_emits_rate_table_only(self):
        comparison = UCREnrichmentHelper.build_comparison(
            procedure_code="99213",
            area=self.area,
            rates=[
                RateRow(
                    percentile=80,
                    amount_cents=19684,
                    source=UCRSource.MEDICARE_PFS,
                    effective_date="2026-01-01",
                ),
                RateRow(
                    percentile=90,
                    amount_cents=24605,
                    source=UCRSource.MEDICARE_PFS,
                    effective_date="2026-01-01",
                ),
            ],
        )
        self.assertIn("[UCR PRICING CONTEXT]", comparison.narrative)
        self.assertIn("Procedure: 99213", comparison.narrative)
        self.assertIn("p80: $196.84", comparison.narrative)
        self.assertIn("p90: $246.05", comparison.narrative)
        # Source URL surfaces so the appeal LLM can cite where rates came from.
        self.assertIn("Source: https://www.cms.gov/", comparison.narrative)
        # No gap math, no billed/allowed/paid lines.
        self.assertNotIn("Gap vs.", comparison.narrative)
        self.assertNotIn("Billed:", comparison.narrative)
        self.assertNotIn("Insurer allowed:", comparison.narrative)


class UnderReimbursementGateTests(TestCase):
    def test_all_three_signals_present(self):
        text = (
            "Your claim was processed as out-of-network. The allowed amount "
            "was below the usual and customary rate for this procedure."
        )
        self.assertTrue(is_under_reimbursement_claim(text))

    def test_alternate_phrasings(self):
        text = "Non-participating provider. Allowed charges were limited to UCR."
        self.assertTrue(is_under_reimbursement_claim(text))

    def test_missing_oon_signal(self):
        text = "The allowed amount was set per the usual and customary rate."
        self.assertFalse(is_under_reimbursement_claim(text))

    def test_missing_allowed_signal(self):
        text = "Out of network claim. Reviewed against usual and customary."
        self.assertFalse(is_under_reimbursement_claim(text))

    def test_missing_uc_signal(self):
        text = "Out of network. Allowed amount was $80.00."
        self.assertFalse(is_under_reimbursement_claim(text))

    def test_empty_or_none(self):
        self.assertFalse(is_under_reimbursement_claim(""))
        self.assertFalse(is_under_reimbursement_claim(None))

    def test_case_insensitive(self):
        text = "OON. ALLOWED AMOUNT below USUAL AND CUSTOMARY rate."
        self.assertTrue(is_under_reimbursement_claim(text))


class SourcePriorityTests(TestCase):
    def test_higher_priority_source_wins_for_same_percentile(self):
        area = UCRGeographicArea.objects.create(kind=UCRAreaKind.ZIP3, code="941")
        _make_rate(area, percentile=80, amount_cents=19684)  # medicare_pfs
        _make_rate(
            area,
            percentile=80,
            amount_cents=21000,
            source=UCRSource.FAIR_HEALTH,
        )
        rows = UCREnrichmentHelper._lookup_rates(  # noqa: SLF001 (test access)
            "99213", area, rate_cache=None
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].source, UCRSource.FAIR_HEALTH)
        self.assertEqual(rows[0].amount_cents, 21000)


class MaybeEnrichEndToEndTests(TestCase):
    def setUp(self):
        self.area = UCRGeographicArea.objects.create(kind=UCRAreaKind.ZIP3, code="941")
        _make_rate(self.area, percentile=50, amount_cents=14763)
        _make_rate(self.area, percentile=80, amount_cents=19684)
        _make_rate(self.area, percentile=90, amount_cents=24605)
        self.denial = Denial.objects.create(
            hashed_email="hash:test",
            procedure="CPT 99213 office visit",
            service_zip="941",
            your_state="CA",
        )

    def test_first_enrichment_writes_lookup_and_context(self):
        result = UCREnrichmentHelper.maybe_enrich(self.denial)
        self.assertIsNotNone(result)
        self.denial.refresh_from_db()
        self.assertEqual(UCRLookup.objects.filter(denial=self.denial).count(), 1)
        self.assertIsNotNone(self.denial.latest_ucr_lookup)
        self.assertIsNotNone(self.denial.ucr_refreshed_at)
        self.assertIn(UCR_CONTEXT_HASH_KEY, self.denial.ucr_context)

    def test_hash_unchanged_short_circuits(self):
        UCREnrichmentHelper.maybe_enrich(self.denial)
        self.denial.refresh_from_db()
        first_refreshed = self.denial.ucr_refreshed_at
        first_lookup_id = self.denial.latest_ucr_lookup_id

        # Re-run: nothing changed, so no new UCRLookup row, no context rewrite.
        UCREnrichmentHelper.maybe_enrich(self.denial)
        self.denial.refresh_from_db()
        self.assertEqual(UCRLookup.objects.filter(denial=self.denial).count(), 1)
        self.assertEqual(self.denial.latest_ucr_lookup_id, first_lookup_id)
        # ucr_refreshed_at gets bumped on every poll cycle.
        self.assertGreaterEqual(self.denial.ucr_refreshed_at, first_refreshed)

    def test_force_creates_new_lookup_even_when_hash_matches(self):
        UCREnrichmentHelper.maybe_enrich(self.denial)
        UCREnrichmentHelper.maybe_enrich(self.denial, force=True)
        self.assertEqual(UCRLookup.objects.filter(denial=self.denial).count(), 2)

    def test_finalized_denial_is_skipped(self):
        self.denial.appeal_result = "submitted"
        self.denial.save(update_fields=["appeal_result"])
        result = UCREnrichmentHelper.maybe_enrich(self.denial)
        self.assertIsNone(result)
        self.assertEqual(UCRLookup.objects.filter(denial=self.denial).count(), 0)

    def test_denial_with_a_decided_outcome_is_skipped(self):
        # A professional's recorded outcome sets no appeal_result.
        self.denial.appeal_outcome = AppealOutcome.WON
        self.denial.save(update_fields=["appeal_outcome"])
        self.assertIsNone(UCREnrichmentHelper.maybe_enrich(self.denial))

    def test_an_outcome_recorded_during_a_refresh_keeps_the_pricing(self):
        # self.denial is the refresh's copy, read before the outcome.
        Denial.objects.filter(pk=self.denial.pk).update(
            appeal_outcome=AppealOutcome.WON
        )
        self.assertIsNone(UCREnrichmentHelper.maybe_enrich(self.denial, force=True))
        self.denial.refresh_from_db()
        self.assertIsNone(self.denial.latest_ucr_lookup)

    def test_a_blank_answer_is_unfinalized_in_the_filter_too(self):
        Denial.objects.filter(pk=self.denial.pk).update(appeal_result="")
        self.denial.refresh_from_db()
        self.assertFalse(self.denial.appeal_finalized())
        self.assertIn(
            self.denial, Denial.objects.filter(Denial.appeal_unfinalized_q())
        )

    def test_denial_still_waiting_on_the_insurer_is_not_finalized(self):
        self.denial.appeal_outcome = AppealOutcome.PENDING
        self.assertFalse(self.denial.appeal_finalized())


class PruneLookupsTests(TestCase):
    def setUp(self):
        self.area = UCRGeographicArea.objects.create(kind=UCRAreaKind.ZIP3, code="941")
        self.denial = Denial.objects.create(hashed_email="hash:test")

    def _make_lookup(self) -> UCRLookup:
        return UCRLookup.objects.create(
            denial=self.denial,
            procedure_code="99213",
            matched_area=self.area,
            rates_snapshot=[],
        )

    @override_settings(UCR_LOOKUP_RETENTION_PER_DENIAL=2)
    def test_trims_oldest_beyond_cap(self):
        for _ in range(5):
            self._make_lookup()
        deleted = UCREnrichmentHelper.prune_lookups(self.denial)
        self.assertEqual(deleted, 3)
        self.assertEqual(UCRLookup.objects.filter(denial=self.denial).count(), 2)

    @override_settings(UCR_LOOKUP_RETENTION_PER_DENIAL=1)
    def test_preserves_latest_ucr_lookup_even_when_old(self):
        # Create the "active" lookup first so it ends up oldest.
        active = self._make_lookup()
        self.denial.latest_ucr_lookup = active
        self.denial.save(update_fields=["latest_ucr_lookup"])

        for _ in range(3):
            self._make_lookup()  # newer rows

        UCREnrichmentHelper.prune_lookups(self.denial)
        self.assertTrue(UCRLookup.objects.filter(pk=active.pk).exists())


class DispatchAttachesToTheRunningActorTests(SimpleTestCase):
    """Web requests dispatch UCR work. ``ucr_refresh_actor_ref.get``
    health-checks the running actor (up to 10s) and can kill and replace it
    (up to 30s more), so a request attaches to it by name instead."""

    def _dispatch(self, running):
        """dispatch_ucr_refresh(42) against a cluster where the actor is
        ``running`` or not; the actor handle and the launcher path's mock."""
        handle = MagicMock()
        if running:
            lookup = patch("ray.get_actor", return_value=handle)
        else:
            lookup = patch("ray.get_actor", side_effect=ValueError("not found"))
        with patch(
            "fighthealthinsurance.base_actor_ref.ray_cluster_available",
            return_value=True,
        ), lookup, patch.object(
            UCRRefreshActorRef,
            "get",
            new_callable=PropertyMock,
            return_value=(handle, None),
        ) as launcher_get:
            dispatch_ucr_refresh(42)
        return handle, launcher_get

    def test_a_running_actor_is_used_without_the_launcher_path(self):
        _, launcher_get = self._dispatch(running=True)
        launcher_get.assert_not_called()

    def test_a_running_actor_gets_the_work(self):
        handle, _ = self._dispatch(running=True)
        handle.refresh_denial.remote.assert_called_once_with(42)

    def test_a_missing_actor_is_started_through_the_launcher_path(self):
        handle, launcher_get = self._dispatch(running=False)
        launcher_get.assert_called_once()

    def _dispatch_with_a_stale_cached_handle(self):
        """dispatch_ucr_refresh(42) with the actor absent, from a process
        whose ``get`` cached a handle while starting it during an earlier
        absence; the stale handle and the one a fresh creation returns."""
        stale = MagicMock()
        fresh = MagicMock()
        actor_class = SimpleNamespace(
            options=lambda **kwargs: SimpleNamespace(remote=lambda: fresh)
        )
        with patch.dict(
            ucr_refresh_actor_ref.__dict__,
            {"get": (stale, None), "_actor_instance": stale},
        ), patch.object(UCRRefreshActorRef, "actor_class", actor_class), patch(
            "fighthealthinsurance.base_actor_ref.ray_cluster_available",
            return_value=True,
        ), patch(
            "ray.get_actor", side_effect=ValueError("not found")
        ):
            dispatch_ucr_refresh(42)
        return stale, fresh

    def test_a_handle_cached_by_an_earlier_absence_gets_no_work(self):
        """The actor it points at is gone, and a call on a dead handle does
        not raise, so the work used to be lost with nothing logged."""
        stale, _ = self._dispatch_with_a_stale_cached_handle()
        stale.refresh_denial.remote.assert_not_called()

    def test_an_actor_missing_again_is_started_afresh(self):
        _, fresh = self._dispatch_with_a_stale_cached_handle()
        fresh.refresh_denial.remote.assert_called_once_with(42)
