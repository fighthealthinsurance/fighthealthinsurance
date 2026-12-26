import inspect
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, AsyncMock, patch
import asyncio
from typing import Optional

from fighthealthinsurance import env_utils
from fighthealthinsurance.ml import ml_models, spend
from fighthealthinsurance.ml.ml_router import (
    MLRouter,
    _EXTERNAL_GENERALIST,
    appeal_backup_names,
)
from fighthealthinsurance.ml.ml_models import (
    DeepInfra,
    ModelDescription,
    RemoteHealthInsurance,
    RemoteModelLike,
    RemotePerplexity,
)


def make_external_mock(
    quality: int = 100, available: bool = True, health_checked_live: bool = True
) -> MagicMock:
    """Build a mock external ``RemoteModelLike`` for router-selection tests.

    Centralizes the attributes ``MLRouter.best_external_models`` reads, so tests
    don't hand-roll them. Defaults to ``health_checked_live=True`` so selection
    relies on ``is_available`` and does not consult the health sweep unless a
    test opts in (by passing ``health_checked_live=False``).
    """
    model = MagicMock(spec=RemoteModelLike)
    model.external = True
    model.quality.return_value = quality
    model.is_available.return_value = available
    model.health_checked_live = health_checked_live
    return model


# The hosted generalist that backs up our own models for summaries and
# questions. Spelled out rather than imported, so a typo in the router's
# constant fails these tests instead of passing them.
GEMMA = "google/gemma-4-26B-A4B-it"


def make_routed_mock(
    quality: int,
    *,
    external: bool = False,
    general: bool = True,
    available: bool = True,
    reply: Optional[str] = None,
    name: Optional[str] = None,
) -> AsyncMock:
    """Build a backend for the summarize and question-routing tests.

    Sets every signal those paths read: quality (bare mocks can't be sorted),
    the general-purpose flag, ``is_available``, and ``health_checked_live``
    True so the health sweep is never consulted. ``reply`` is what
    ``_infer_no_context`` returns; None means "nothing usable". ``name``
    only labels the mock, so a failing order assertion is readable.
    """
    model = AsyncMock(spec=RemoteModelLike, name=name)
    model.external = external
    model.quality.return_value = quality
    model.supports_general_instructions.return_value = general
    model.is_available.return_value = available
    model.health_checked_live = True
    model._infer_no_context.return_value = reply
    return model


def install_models(
    router: MLRouter,
    internals: list,
    externals: Optional[dict] = None,
) -> None:
    """Register mocks where MLRouter.__init__ would put them: internals in
    cost order, externals by name AND in the external and all-models pools,
    so a path that reached for an external any other way would find one."""
    externals = externals or {}
    router.internal_models_by_cost = list(internals)
    router.external_models_by_cost = [m for ms in externals.values() for m in ms]
    router.all_models_by_cost = list(internals) + router.external_models_by_cost
    router.models_by_name = dict(externals)


class TestRouterHermeticity(unittest.TestCase):
    """The unit suite's router must not see ambient backends.

    conftest.py scrubs the provider credential / backend host environment
    variables so a unit-suite ``MLRouter()`` composes identically on every
    machine. If this fails, a backend was registered from the surrounding
    environment: some env var read in ml_models.py is missing from
    ``_AMBIENT_BACKEND_ENV_VARS`` in tests/parallel-unit/conftest.py. Left
    unfixed, routing tests assert against a machine-dependent model pool
    and a selected live backend turns unit tests into real provider calls.
    """

    def test_fresh_router_loads_no_models_from_the_environment(self):
        router = MLRouter()
        # Check every pool the router builds: context-only models live in
        # their own list (not all_models_by_cost), so asserting one pool
        # could pass while an environment-backed context-only model stayed
        # registered (PR review).
        leaked = {
            "all_models_by_cost": [str(m) for m in router.all_models_by_cost],
            "context_only_models_by_cost": [
                str(m) for m in router.context_only_models_by_cost
            ],
            "models_by_name": sorted(router.models_by_name),
            # Chat-only providers (DeepInfra's chat roster, LunaRoute)
            # register here and nowhere else.
            "chat_outside_models_by_name": sorted(router.chat_outside_models_by_name),
        }
        self.assertEqual(
            leaked,
            {
                "all_models_by_cost": [],
                "context_only_models_by_cost": [],
                "models_by_name": [],
                "chat_outside_models_by_name": [],
            },
            "MLRouter picked up backends from the environment inside the "
            "unit suite; extend _AMBIENT_BACKEND_ENV_VARS in "
            "tests/parallel-unit/conftest.py to cover the env var(s) involved.",
        )

    def test_the_suite_points_the_dotenv_fallback_at_no_file(self):
        """conftest.py keeps the repo's .env, and any real keys in it, away."""
        self.assertIsNone(env_utils.LOCAL_DOTENV_PATH)

    def test_a_backend_key_in_dotenv_does_not_register_under_tests(self):
        """A .env with a backend key, right where the helper looks, is ignored.

        The backends fall back to .env for a setting the environment lacks,
        but get_env_variable refuses that fallback under the test
        configurations and pytest. With the conftest's own measure set aside
        and a fake key waiting in the file, only that refusal stands between
        the key and a registered backend.
        """
        with tempfile.TemporaryDirectory() as tmp:
            dotenv = Path(tmp) / ".env"
            dotenv.write_text(
                "ANTHROPIC_API_KEY=fake-key-for-the-hermeticity-test\n"
                "HEALTH_BACKEND_HOST=backend.invalid\n"
            )
            with (
                patch.dict(os.environ),
                patch.object(env_utils, "LOCAL_DOTENV_PATH", dotenv),
            ):
                os.environ.pop("ANTHROPIC_API_KEY", None)
                os.environ.pop("HEALTH_BACKEND_HOST", None)
                router = MLRouter()
        self.assertEqual(sorted(router.models_by_name), [])
        self.assertEqual(router.all_models_by_cost, [])


class TestMLRouterGenerateTextBackendNames(unittest.TestCase):
    """Tests for MLRouter.generate_text_backend_names method."""

    def setUp(self):
        """Set up test fixtures."""
        self.router = MLRouter()

    def test_generate_text_backend_names_returns_friendly_names(self):
        """Test that generate_text_backend_names returns friendly names (keys from models_by_name).

        This is a regression test for a bug where the method was returning internal
        model paths (e.g., 'TotallyLegitCo/fighthealthinsurance_model_v0.5') instead
        of friendly names (e.g., 'fhi-legacy').
        """
        # Create mock models
        mock_model1 = MagicMock(spec=RemoteModelLike)
        mock_model1.external = False
        mock_model1.model = "internal/path/model1"  # Internal path, NOT friendly name

        mock_model2 = MagicMock(spec=RemoteModelLike)
        mock_model2.external = False
        mock_model2.model = "internal/path/model2"

        # Set up router with friendly names as keys
        self.router.internal_models_by_cost = [mock_model1, mock_model2]
        self.router.models_by_name = {
            "friendly-name-1": [mock_model1],
            "friendly-name-2": [mock_model2],
        }

        # Get the names
        names = self.router.generate_text_backend_names(use_external=False)

        # Ensure at least one model is returned so the test is meaningful
        self.assertGreater(
            len(names),
            0,
            "Expected at least one model name to be returned for this test to be meaningful",
        )

        # Names should be the friendly names (keys), not internal paths
        for name in names:
            self.assertIn(
                name,
                self.router.models_by_name,
                f"Returned name '{name}' is not a key in models_by_name. "
                f"Available keys: {list(self.router.models_by_name.keys())}",
            )
            # Should NOT be the internal path
            self.assertNotIn(
                "/",
                name,
                f"Name '{name}' looks like an internal path, not a friendly name",
            )

    def test_generate_text_backend_names_can_be_looked_up(self):
        """Test that all returned names can be looked up in models_by_name.

        This ensures the names returned are actually usable for model lookup.
        """
        # Use real router initialization (which may have real or no models)
        names = self.router.generate_text_backend_names(use_external=False)

        # Every name returned should be a valid key in models_by_name
        for name in names:
            self.assertIn(
                name,
                self.router.models_by_name,
                f"Name '{name}' returned by generate_text_backend_names cannot be "
                f"looked up in models_by_name. This would cause 'No backend for {name}' errors.",
            )


class TestAppealBackupNames(unittest.TestCase):
    """The appeals backup pass never repeats a name the primary pass called."""

    def test_keeps_only_names_the_primary_did_not_call_in_order(self):
        self.assertEqual(
            appeal_backup_names(
                ["fhi-a", "fhi-b", "ext-2", "ext-1"], ["fhi-b", "fhi-a"]
            ),
            ["ext-2", "ext-1"],
        )

    def test_is_empty_when_the_backup_list_is_the_primary_list(self):
        """An opt-out denial: both lists are the internal names."""
        self.assertEqual(appeal_backup_names(["fhi-a", "fhi-b"], ["fhi-a", "fhi-b"]), [])


class TestMLRouterChatBackends(unittest.TestCase):
    """Tests for MLRouter chat-related methods."""

    def setUp(self):
        """Set up test fixtures."""
        # Create a minimal router instance
        self.router = MLRouter()

    def test_get_chat_backends_with_fallback_no_external(self):
        """Test get_chat_backends_with_fallback with use_external=False."""
        primary_models, fallback_models = self.router.get_chat_backends_with_fallback(
            use_external=False
        )

        # Primary models should be returned
        self.assertIsInstance(primary_models, list)
        # Fallback models should be empty when use_external=False
        self.assertEqual(len(fallback_models), 0)
        self.assertIsInstance(fallback_models, list)

    def test_get_chat_backends_with_fallback_with_external(self):
        """With use_external=True the externals participate in the fan-out.

        They now join the PRIMARY list, and the fallback list carries only
        externals not already there (so a retry can't issue the same request
        to the same backend twice).
        """
        self.router.external_models_by_cost = [
            make_external_mock(quality=80),
            make_external_mock(quality=90),
            make_external_mock(quality=70),
        ]

        primary_models, fallback_models = self.router.get_chat_backends_with_fallback(
            use_external=True
        )

        self.assertIsInstance(primary_models, list)
        externals_in_primary = [
            m for m in primary_models if getattr(m, "external", False)
        ]
        self.assertGreater(len(externals_in_primary), 0)
        # Anything left in fallback must be external and not already primary.
        primary_ids = {id(m) for m in primary_models}
        for model in fallback_models:
            self.assertTrue(model.external)
            self.assertNotIn(id(model), primary_ids)

    def test_chat_externals_are_quality_ordered(self):
        """The externals offered for chat are best-quality first."""
        self.router.external_models_by_cost = [
            make_external_mock(quality=60),
            make_external_mock(quality=95),
            make_external_mock(quality=75),
        ]

        primary_models, _ = self.router.get_chat_backends_with_fallback(
            use_external=True
        )

        qualities = [
            m.quality() for m in primary_models if getattr(m, "external", False)
        ]
        self.assertEqual(qualities, sorted(qualities, reverse=True))

    def test_chat_externals_limited_to_three(self):
        """At most the best ~3 externals join the chat fan-out."""
        self.router.external_models_by_cost = [
            make_external_mock(quality=50 + i) for i in range(10)
        ]

        primary_models, _ = self.router.get_chat_backends_with_fallback(
            use_external=True
        )

        externals = [m for m in primary_models if getattr(m, "external", False)]
        self.assertEqual(len(externals), 3)

    def test_get_chat_backends_with_fallback_no_external_available(self):
        """Test behavior when no external models are available."""
        # Create only internal models
        mock_int_model1 = MagicMock(spec=RemoteModelLike)
        mock_int_model1.external = False

        mock_int_model2 = MagicMock(spec=RemoteModelLike)
        mock_int_model2.external = False

        self.router.all_models_by_cost = [mock_int_model1, mock_int_model2]
        self.router.external_models_by_cost = []

        primary_models, fallback_models = self.router.get_chat_backends_with_fallback(
            use_external=True
        )

        # Primary models should be returned
        self.assertIsInstance(primary_models, list)
        # Fallback should be empty since no external models exist
        self.assertEqual(len(fallback_models), 0)

    def test_get_chat_backends_with_fallback_calls_get_chat_backends(self):
        """Test that get_chat_backends_with_fallback reuses get_chat_backends."""
        with patch.object(
            self.router, "get_chat_backends", return_value=["mock_model"]
        ) as mock_get_chat:
            primary_models, _ = self.router.get_chat_backends_with_fallback(
                use_external=False
            )

            # Verify get_chat_backends was called with use_external=False
            mock_get_chat.assert_called_once_with(use_external=False)
            self.assertEqual(primary_models, ["mock_model"])

    def test_externals_join_primary_fanout_when_enabled(self):
        """With use_external=True, external models participate in the PRIMARY
        fan-out (scoring keeps preferring internals when they answer well);
        they are not only a retry fallback."""
        self.router.external_models_by_cost = [
            make_external_mock(quality=90),
            make_external_mock(quality=80),
        ]

        primary_models, fallback_models = self.router.get_chat_backends_with_fallback(
            use_external=True
        )

        external_in_primary = [
            m for m in primary_models if getattr(m, "external", False)
        ]
        self.assertEqual(len(external_in_primary), 2)
        # They are NOT repeated in the fallback list: build_retry_calls
        # iterates both, so a backend in each would get four identical
        # requests per retry.
        self.assertEqual(fallback_models, [])

    def test_externals_are_not_duplicated_across_primary_and_fallback(self):
        """build_retry_calls fans out over model_backends AND fallback_backends,
        so a backend in both lists received four byte-identical requests per
        retry — doubled paid spend and rate-limit pressure on exactly the turns
        that already failed."""
        self.router.external_models_by_cost = [
            make_external_mock(quality=90),
            make_external_mock(quality=80),
        ]

        primary_models, fallback_models = self.router.get_chat_backends_with_fallback(
            use_external=True
        )

        overlap = {id(m) for m in primary_models} & {id(m) for m in fallback_models}
        self.assertEqual(overlap, set(), "externals appear in both fan-out lists")

    def test_internal_chat_backends_ordered_by_quality(self):
        """The internal slots go to the STRONGEST available internals, not the
        cheapest (stable sort: equal quality keeps cost order)."""

        def make_internal_mock(quality: int) -> MagicMock:
            model = MagicMock(spec=RemoteModelLike)
            model.external = False
            model.quality.return_value = quality
            model.is_available.return_value = True
            model.health_checked_live = True
            return model

        weak_cheap = make_internal_mock(quality=101)
        strong_pricier = make_internal_mock(quality=200)
        self.router.internal_models_by_cost = [weak_cheap, strong_pricier]
        self.router.models_by_name = {}

        models = self.router.get_chat_backends(use_external=False)

        self.assertEqual(models, [strong_pricier, weak_cheap])

    def test_chat_fan_out_shape_with_the_production_backends(self):
        """The strongest fhi backend leads with two calls, the externals
        follow, and the other internals get one call each. The May fine-tune
        sorts first by name, which is how it used to lead with three calls."""
        may = make_routed_mock(200, name="may")
        alpha = make_routed_mock(210, name="alpha")
        legacy = make_routed_mock(101, general=False, name="legacy")
        strong_ext = make_routed_mock(98, external=True, name="strong-ext")
        weak_ext = make_routed_mock(92, external=True, name="weak-ext")
        install_models(
            self.router,
            [legacy, may, alpha],
            {"strong": [strong_ext], "weak": [weak_ext]},
        )
        self.router.models_by_name.update(
            {
                "fhi-2025-may": [may],
                "fhi-local": [alpha],
                "fhi-legacy": [legacy],
            }
        )

        with_external = self.router.get_chat_backends(use_external=True)
        internal_only = self.router.get_chat_backends(use_external=False)

        self.assertEqual(with_external, [alpha, alpha, strong_ext, weak_ext, may])
        self.assertEqual(internal_only, [alpha, alpha, may])


class TestMLRouterAppealOnlyBackends(unittest.TestCase):
    """The appeal-text fine-tune stays out of the instruction-following pools.

    fhi-legacy answers a chat turn with blank lines and stray digits, so every
    fan-out that included it spent a slot and a timeout on a dead candidate --
    and on at least one turn a hallucinated reply beat the real tool call.
    """

    def setUp(self):
        self.router = MLRouter()
        self.general = self._internal(quality=200, general=True)
        self.appeal_only = self._internal(quality=101, general=False)
        self.router.internal_models_by_cost = [self.appeal_only, self.general]
        self.router.all_models_by_cost = [self.appeal_only, self.general]
        self.router.models_by_name = {
            "fhi-legacy": [self.appeal_only],
            "fhi-2025": [self.general],
        }

    @staticmethod
    def _internal(quality: int, general: bool) -> MagicMock:
        model = MagicMock(spec=RemoteModelLike)
        model.external = False
        model.quality.return_value = quality
        model.is_available.return_value = True
        model.health_checked_live = True
        model.supports_general_instructions.return_value = general
        return model

    def test_chat_excludes_the_appeal_only_backend(self):
        models = self.router.get_chat_backends(use_external=False)
        self.assertNotIn(self.appeal_only, models)
        self.assertIn(self.general, models)

    def test_chat_doubles_a_general_fhi_backend_not_the_appeal_only_one(self):
        # The doubled chat slot goes to the strongest fhi backend, with ties
        # broken by name, so give the appeal-only backend the higher quality
        # AND the name that sorts first -- otherwise the assertion passes
        # whether or not the capability filter runs.
        self.appeal_only.quality.return_value = 999
        self.router.models_by_name = {
            "fhi-aaa-appeal": [self.appeal_only],
            "fhi-zzz-chat": [self.general],
        }

        models = self.router.get_chat_backends(use_external=False)

        # Twice as the lead, and not again among the internals.
        self.assertEqual(models.count(self.general), 2)
        self.assertNotIn(self.appeal_only, models)

    def test_chat_keeps_the_doubled_slot_when_every_fhi_backend_is_narrow(self):
        # Fail open: a deployment whose only fhi backend is the appeal
        # fine-tune should still get its doubled slot rather than silently
        # dropping it.
        self.router.internal_models_by_cost = [self.appeal_only]
        self.router.all_models_by_cost = [self.appeal_only]
        self.router.models_by_name = {"fhi-legacy": [self.appeal_only]}

        models = self.router.get_chat_backends(use_external=False)

        self.assertGreaterEqual(models.count(self.appeal_only), 2)

    def test_the_narrow_fallback_is_logged_once_per_window(self):
        """While the general-purpose model is down every QA and chat call
        falls back to the fine-tune; one WARNING per call said nothing new."""
        from loguru import logger

        from fighthealthinsurance.ml import ml_router as router_module

        seen = []
        sink = logger.add(
            lambda m: seen.append(m.record["level"].name),
            level="DEBUG",
            filter=lambda r: "no general-purpose backend" in r["message"],
        )
        router_module._narrow_fallback_logged_at.clear()
        try:
            for _ in range(3):
                self.assertEqual(
                    self.router._general_purpose_only([self.appeal_only], "chat"),
                    [self.appeal_only],
                )
        finally:
            logger.remove(sink)
            router_module._narrow_fallback_logged_at.clear()

        self.assertEqual(seen, ["WARNING", "DEBUG", "DEBUG"])

    def test_best_internal_model_skips_the_appeal_only_backend(self):
        # The appeal fine-tune is not the strongest here, but this also has
        # to hold when it is -- quality alone would pick it for chat
        # synthesis and document parsing.
        self.appeal_only.quality.return_value = 999
        self.assertIs(self.router.best_internal_model(), self.general)

    def test_generation_can_still_ask_for_the_appeal_only_backend(self):
        self.appeal_only.quality.return_value = 999
        self.assertIs(
            self.router.best_internal_model(general_only=False), self.appeal_only
        )

    def test_general_purpose_internal_models_excludes_the_appeal_only_backend(self):
        pool = self.router.general_purpose_internal_models()
        self.assertEqual(pool, [self.general])

    def test_general_purpose_internal_models_leaves_out_a_backend_the_sweep_found_down(
        self,
    ):
        """The default pool of the one-shot inference helpers is health
        gated like every other pool: a vLLM the last sweep marked down is
        not tried first by every document and extraction helper."""
        from fighthealthinsurance.ml.health_status import health_status

        down = self._internal(quality=150, general=True)
        down.health_checked_live = False
        self.router.internal_models_by_cost = [self.appeal_only, down, self.general]
        with patch.object(
            health_status, "model_ok", side_effect=lambda m: m is not down
        ):
            pool = self.router.general_purpose_internal_models()
        self.assertEqual(pool, [self.general])

    def test_general_purpose_internal_models_keeps_a_down_general_backend_over_the_appeal_only_one(
        self,
    ):
        """Capability before availability: when the only general-purpose
        backend is down, the pool fails open to it, never to the appeal
        fine-tune the sweep still finds up."""
        from fighthealthinsurance.ml.health_status import health_status

        self.general.health_checked_live = False
        self.appeal_only.health_checked_live = False
        with patch.object(
            health_status, "model_ok", side_effect=lambda m: m is not self.general
        ):
            pool = self.router.general_purpose_internal_models()
        self.assertEqual(pool, [self.general])

    def test_entity_extraction_excludes_the_appeal_only_backend(self):
        self.assertNotIn(
            self.appeal_only, self.router.entity_extract_backends(use_external=False)
        )
        self.assertNotIn(
            self.appeal_only, self.router.entity_extract_backends(use_external=True)
        )

    def test_qa_excludes_the_appeal_only_backend(self):
        self.assertNotIn(self.appeal_only, self.router.partial_qa_backends())
        self.assertNotIn(
            self.appeal_only, self.router.full_qa_backends(use_external=False)
        )

    def test_generation_still_uses_the_appeal_only_backend(self):
        # It is the model actually fine-tuned for this, so appeals and prior
        # auth keep it.
        self.assertIn(self.appeal_only, self.router.get_prior_auth_backends())
        self.assertIn(
            self.appeal_only, self.router.generate_text_backends(use_external=False)
        )

    def test_fails_open_when_every_backend_is_appeal_only(self):
        # Better a long-shot candidate than no chat at all.
        self.router.internal_models_by_cost = [self.appeal_only]
        self.router.models_by_name = {"fhi-legacy": [self.appeal_only]}

        self.assertIn(self.appeal_only, self.router.get_chat_backends())


class TestAppealOnlyModelCapability(unittest.TestCase):
    """The capability flag itself, on the classes that set it."""

    @staticmethod
    def _bare(cls):
        # The backends' __init__ wants live config; the capability flag is a
        # property of the class, so an uninitialized instance is enough (and
        # is a real instance, unlike passing None as self).
        return object.__new__(cls)

    def test_legacy_fhi_backend_is_not_general_purpose(self):
        self.assertFalse(
            self._bare(RemoteHealthInsurance).supports_general_instructions()
        )

    def test_models_are_general_purpose_by_default(self):
        # RemoteModelLike is abstract, so a new backend that inherits the
        # default without overriding it is what we actually want to check.
        class _NewBackend(RemoteModelLike):
            async def _infer(self, *args, **kwargs):  # pragma: no cover
                return None

        self.assertTrue(self._bare(_NewBackend).supports_general_instructions())


class TestMLRouterBestExternalModels(unittest.TestCase):
    """Tests for MLRouter.best_external_models (quality + health selection)."""

    def setUp(self):
        self.router = MLRouter()

    def test_orders_by_quality_and_limits(self):
        """Returns the highest-quality models, capped at the limit."""
        # external_models_by_cost is cost-ordered; selection re-sorts by quality.
        self.router.external_models_by_cost = [
            make_external_mock(quality=70),
            make_external_mock(quality=95),
            make_external_mock(quality=60),
            make_external_mock(quality=88),
            make_external_mock(quality=99),
        ]

        result = self.router.best_external_models(limit=3)

        self.assertEqual([m.quality() for m in result], [99, 95, 88])

    def test_defaults_to_three(self):
        """The default limit is ~3 external models."""
        self.router.external_models_by_cost = [
            make_external_mock(quality=50 + i) for i in range(8)
        ]

        result = self.router.best_external_models()

        self.assertEqual(len(result), 3)

    def test_excludes_unavailable_models(self):
        """Models failing the availability check are skipped."""
        up = make_external_mock(quality=80, available=True)
        down = make_external_mock(quality=99, available=False)
        self.router.external_models_by_cost = [down, up]

        result = self.router.best_external_models(limit=3)

        self.assertIn(up, result)
        self.assertNotIn(down, result)

    def test_quality_ties_break_by_cost_order(self):
        """Equal quality preserves cost order (stable sort over the
        cost-ordered input), so the cheaper model is tried first."""
        cheaper = make_external_mock(quality=90)
        pricier = make_external_mock(quality=90)
        # external_models_by_cost is cost-ordered: cheaper first.
        self.router.external_models_by_cost = [cheaper, pricier]

        result = self.router.best_external_models(limit=2)

        self.assertEqual(result, [cheaper, pricier])

    def test_skips_sweep_for_live_checked_models(self):
        """Live-checked models (paid providers) are gated by is_available only;
        the stale sweep result is not consulted for them."""
        from fighthealthinsurance.ml.health_status import health_status

        model = make_external_mock(quality=80, health_checked_live=True)
        self.router.external_models_by_cost = [model]
        with patch.object(health_status, "model_ok", return_value=False) as model_ok:
            result = self.router.best_external_models(limit=3)

        self.assertEqual(result, [model])
        model_ok.assert_not_called()

    def test_excludes_models_failing_cached_health_check(self):
        """A sweep-checked model (e.g. DeepInfra) that the last health check
        marked down is skipped, using the cached result (no live probe)."""
        from fighthealthinsurance.ml.health_status import health_status

        healthy = make_external_mock(quality=80, health_checked_live=False)
        down = make_external_mock(quality=99, health_checked_live=False)
        self.router.external_models_by_cost = [down, healthy]
        with patch.object(
            health_status, "model_ok", side_effect=lambda m: m is not down
        ):
            result = self.router.best_external_models(limit=3)

        self.assertIn(healthy, result)
        self.assertNotIn(down, result)

    def test_unknown_cached_health_fails_open(self):
        """A sweep-checked model the last sweep hasn't probed yet (model_ok is
        None) is still offered — assume available until a real check says no."""
        from fighthealthinsurance.ml.health_status import health_status

        model = make_external_mock(quality=80, health_checked_live=False)
        self.router.external_models_by_cost = [model]
        with patch.object(health_status, "model_ok", return_value=None):
            result = self.router.best_external_models(limit=3)

        self.assertEqual(result, [model])

    def test_empty_when_no_external_models(self):
        """No external models registered yields an empty list."""
        self.router.external_models_by_cost = []

        self.assertEqual(self.router.best_external_models(), [])

    def test_generate_text_backends_fallback_honors_availability_gate(self):
        """With no internal models and every external unavailable, the
        all-models fallback must not re-offer the filtered-out externals."""
        down = make_external_mock(quality=90, available=False)
        self.router.models_by_name = {}
        self.router.internal_models_by_cost = []
        self.router.external_models_by_cost = [down]
        self.router.all_models_by_cost = [down]

        result = self.router.generate_text_backends(use_external=True)

        self.assertEqual(result, [])

    def test_full_qa_backends_includes_available_gemma(self):
        """With no internal backend, an available gemma-4 external is offered
        for QA with use_external."""
        gemma = make_external_mock(quality=80)
        self.router.models_by_name = {"google/gemma-4-26B-A4B-it": [gemma]}
        self.router.internal_models_by_cost = []

        result = self.router.full_qa_backends(use_external=True)

        self.assertIn(gemma, result)

    def test_full_qa_backends_skips_unavailable_gemma(self):
        """The named gemma-4 QA append honors the availability gate: a
        rate-limited/down backend must not be handed to question generation,
        which waits on every fanned-out task until the timeout."""
        down = make_external_mock(quality=80, available=False)
        self.router.models_by_name = {"google/gemma-4-26B-A4B-it": [down]}
        self.router.internal_models_by_cost = []

        result = self.router.full_qa_backends(use_external=True)

        self.assertNotIn(down, result)


class TestContextOnlyModelFlag(unittest.TestCase):
    """Tests for the context_only flag and how the router handles it."""

    def test_default_model_is_not_context_only(self):
        """Models default to not being context-only."""
        with patch.dict(
            "os.environ",
            {"HEALTH_BACKEND_HOST": "localhost", "HEALTH_BACKEND_PORT": "80"},
        ):
            model = RemoteHealthInsurance(model="test")
        self.assertFalse(model.context_only)

    def test_perplexity_is_context_only(self):
        """Perplexity is flagged as context-only (citations / research only)."""
        with patch.dict("os.environ", {"PERPLEXITY_API": "test-token"}):
            model = RemotePerplexity(model="sonar")
        self.assertTrue(model.context_only)

    def _make_backend(self, descriptions):
        class FakeBackend:
            @classmethod
            def models(cls):
                return descriptions

        return FakeBackend

    def test_context_only_model_kept_out_of_generation_pools(self):
        """Context-only models must not appear in the general generation pools
        but should remain reachable by name for context-building tasks."""
        internal_model = MagicMock(spec=RemoteModelLike)
        internal_model.external = False
        internal_model.context_only = False

        external_model = MagicMock(spec=RemoteModelLike)
        external_model.external = True
        external_model.context_only = False

        context_model = MagicMock(spec=RemoteModelLike)
        context_model.external = True
        context_model.context_only = True

        descriptions = [
            ModelDescription(
                cost=2, name="fhi", internal_name="fhi", model=internal_model
            ),
            ModelDescription(
                cost=8, name="ext", internal_name="ext", model=external_model
            ),
            ModelDescription(
                cost=100, name="sonar", internal_name="sonar", model=context_model
            ),
        ]
        fake_backend = self._make_backend(descriptions)

        with patch(
            "fighthealthinsurance.ml.ml_router.candidate_model_backends",
            [fake_backend],
        ):
            router = MLRouter()

        # Tracked in the dedicated context-only pool.
        self.assertIn(context_model, router.context_only_models_by_cost)
        # Excluded from every general generation pool.
        self.assertNotIn(context_model, router.all_models_by_cost)
        self.assertNotIn(context_model, router.external_models_by_cost)
        self.assertNotIn(context_model, router.internal_models_by_cost)
        # Regular models still populate the generation pools.
        self.assertIn(internal_model, router.internal_models_by_cost)
        self.assertIn(external_model, router.external_models_by_cost)
        # Still reachable by name so citation/context methods can use it.
        self.assertIn(context_model, router.models_by_name["sonar"])

    def test_context_only_model_not_used_for_text_generation(self):
        """The text generation backend list excludes context-only models."""
        external_model = MagicMock(spec=RemoteModelLike)
        external_model.external = True
        external_model.context_only = False

        context_model = MagicMock(spec=RemoteModelLike)
        context_model.external = True
        context_model.context_only = True

        descriptions = [
            ModelDescription(
                cost=8, name="ext", internal_name="ext", model=external_model
            ),
            ModelDescription(
                cost=100, name="sonar", internal_name="sonar", model=context_model
            ),
        ]
        fake_backend = self._make_backend(descriptions)

        with patch(
            "fighthealthinsurance.ml.ml_router.candidate_model_backends",
            [fake_backend],
        ):
            router = MLRouter()

        backends = router.generate_text_backends(use_external=True)
        self.assertNotIn(context_model, backends)


class TestMLRouterSummarize(unittest.TestCase):
    """MLRouter.summarize gates the external model on use_external so PHI
    (e.g. a long denial letter) is never sent externally for an opt-out
    denial, asks our strongest healthy internal before the external model,
    and caps input size via max_input_chars."""

    def setUp(self):
        self.router = MLRouter()
        # Start every test from an explicitly empty model pool: each test
        # installs exactly the mocks it asserts on, so selection can never
        # fall through to a model the test didn't declare.
        self.router.models_by_name = {}
        self.router.internal_models_by_cost = []
        self.router.external_models_by_cost = []

    async def async_test_use_external_false_never_selects_gemma(self):
        gemma = AsyncMock(spec=RemoteModelLike)
        gemma._infer_no_context.return_value = "external summary"
        internal = AsyncMock(spec=RemoteModelLike)
        internal._infer_no_context.return_value = "internal summary"
        self.router.models_by_name = {"google/gemma-4-26B-A4B-it": [gemma]}
        self.router.internal_models_by_cost = [internal]

        result = await self.router.summarize(
            "denial letter", "some text", use_external=False
        )

        gemma._infer_no_context.assert_not_called()
        internal._infer_no_context.assert_called_once()
        self.assertEqual(result, "internal summary")

    def test_use_external_false_never_selects_gemma(self):
        asyncio.run(self.async_test_use_external_false_never_selects_gemma())

    async def async_test_use_external_true_prefers_a_healthy_internal(self):
        """Our own model gets the first try even when the external one is
        allowed, and a usable answer from it means Gemma is never asked."""
        internal = make_routed_mock(210, reply="internal summary")
        gemma = make_routed_mock(80, external=True, reply="external summary")
        install_models(self.router, [internal], {GEMMA: [gemma]})

        result = await self.router.summarize("article", "text", use_external=True)

        internal._infer_no_context.assert_awaited_once()
        gemma._infer_no_context.assert_not_awaited()
        self.assertEqual(result, "internal summary")

    def test_use_external_true_prefers_a_healthy_internal(self):
        asyncio.run(self.async_test_use_external_true_prefers_a_healthy_internal())

    async def async_test_use_external_true_falls_back_to_gemma(self):
        """When the healthy internal answers with nothing usable, or raises,
        Gemma still rescues the summary."""
        for label, failure in (
            ("returns nothing", {"return_value": None}),
            ("raises", {"side_effect": RuntimeError("500 from our backend")}),
        ):
            with self.subTest(label):
                internal = make_routed_mock(210)
                internal._infer_no_context.configure_mock(**failure)
                gemma = make_routed_mock(80, external=True, reply="external summary")
                install_models(self.router, [internal], {GEMMA: [gemma]})

                result = await self.router.summarize(
                    "article", "text", use_external=True
                )

                # Both were asked, and Gemma's usable answer ends the walk, so
                # the internal went first; otherwise this proves nothing about
                # falling back.
                internal._infer_no_context.assert_awaited_once()
                gemma._infer_no_context.assert_awaited_once()
                self.assertEqual(result, "external summary")

    def test_use_external_true_falls_back_to_gemma(self):
        asyncio.run(self.async_test_use_external_true_falls_back_to_gemma())

    async def async_test_tries_the_strongest_internal_first(self):
        """Cost order lists the cheaper, weaker internal first; the summary
        still goes to the stronger one."""
        weaker = make_routed_mock(200, reply="summary from the weaker model")
        stronger = make_routed_mock(210, reply="summary from the stronger model")
        install_models(self.router, [weaker, stronger])

        result = await self.router.summarize("denial", "text", use_external=False)

        stronger._infer_no_context.assert_awaited_once()
        weaker._infer_no_context.assert_not_awaited()
        self.assertEqual(result, "summary from the stronger model")

    def test_tries_the_strongest_internal_first(self):
        asyncio.run(self.async_test_tries_the_strongest_internal_first())

    async def async_test_deepinfra_only_deployment_still_summarizes(self):
        """With no internal backend at all, Gemma is the whole list; without
        it summarize() would quietly return None."""
        gemma = make_routed_mock(80, external=True, reply="external summary")
        install_models(self.router, [], {GEMMA: [gemma]})

        result = await self.router.summarize("article", "text", use_external=True)

        self.assertEqual(result, "external summary")

    def test_deepinfra_only_deployment_still_summarizes(self):
        asyncio.run(self.async_test_deepinfra_only_deployment_still_summarizes())

    async def async_test_literature_summaries_describe_the_publication(self):
        """A case report's patient must not read as the person appealing."""
        gemma = make_routed_mock(80, external=True, reply="external summary")
        install_models(self.router, [], {GEMMA: [gemma]})

        await self.router.summarize(
            "article", "text", use_external=True, literature=True
        )

        prompt = gemma._infer_no_context.await_args.kwargs["prompt"]
        self.assertIn("A published case report describes", prompt)
        self.assertIn("never call them 'the patient'", prompt)

    def test_literature_summaries_describe_the_publication(self):
        asyncio.run(self.async_test_literature_summaries_describe_the_publication())

    async def async_test_plain_summaries_keep_their_prompt(self):
        gemma = make_routed_mock(80, external=True, reply="external summary")
        install_models(self.router, [], {GEMMA: [gemma]})

        await self.router.summarize("article", "text", use_external=True)

        prompt = gemma._infer_no_context.await_args.kwargs["prompt"]
        self.assertNotIn("A published case report describes", prompt)

    def test_plain_summaries_keep_their_prompt(self):
        asyncio.run(self.async_test_plain_summaries_keep_their_prompt())

    async def async_test_appeal_only_internal_waits_behind_gemma(self):
        """fhi-legacy's digit soup passes the length check, so when it is the
        only internal left it must not go ahead of Gemma."""
        legacy = make_routed_mock(101, general=False, reply="1\n2\n3\n4\n5\n6\n7\n8")
        gemma = make_routed_mock(80, external=True, reply="external summary")
        install_models(self.router, [legacy], {GEMMA: [gemma]})

        result = await self.router.summarize("article", "text", use_external=True)

        legacy._infer_no_context.assert_not_awaited()
        self.assertEqual(result, "external summary")

    def test_appeal_only_internal_waits_behind_gemma(self):
        asyncio.run(self.async_test_appeal_only_internal_waits_behind_gemma())

    async def async_test_marked_down_internals_are_not_asked_beside_gemma(self):
        """Internals the health signals marked down are left out while a
        healthy Gemma can answer: each would cost a full timeout per article
        for an answer it most likely can't give."""
        down_a = make_routed_mock(200, available=False)
        down_b = make_routed_mock(210, available=False)
        gemma = make_routed_mock(80, external=True)
        install_models(self.router, [down_a, down_b], {GEMMA: [gemma]})
        # Nobody answers, so summarize() walks the whole list and the order
        # it asked in is the order it holds.
        asked: list[str] = []
        for name, model in (("a", down_a), ("b", down_b), ("gemma", gemma)):
            model._infer_no_context.side_effect = (
                lambda *args, _name=name, **kwargs: asked.append(_name)
            )

        result = await self.router.summarize("article", "text", use_external=True)

        self.assertIsNone(result)
        self.assertEqual(asked, ["gemma"])

    def test_marked_down_internals_are_not_asked_beside_gemma(self):
        asyncio.run(self.async_test_marked_down_internals_are_not_asked_beside_gemma())

    async def async_test_use_external_false_with_everything_down_stays_internal(
        self,
    ):
        """The opt-out guarantee holds on the last-resort branch too: with
        every internal marked down and a healthy Gemma registered, a patient
        who turned external models off still never reaches it."""
        down = make_routed_mock(210, available=False)
        legacy = make_routed_mock(101, general=False, available=False)
        gemma = make_routed_mock(80, external=True, reply="external summary")
        install_models(self.router, [legacy, down], {GEMMA: [gemma]})

        result = await self.router.summarize(
            "denial letter", "text", use_external=False
        )

        # Our own marked-down model is still tried (fail open) ...
        down._infer_no_context.assert_awaited_once()
        # ... but nothing ever leaves.
        gemma._infer_no_context.assert_not_awaited()
        self.assertIsNone(result)

    def test_use_external_false_with_everything_down_stays_internal(self):
        asyncio.run(
            self.async_test_use_external_false_with_everything_down_stays_internal()
        )

    async def async_test_max_input_chars_caps_source_text(self):
        internal = AsyncMock(spec=RemoteModelLike)
        internal._infer_no_context.return_value = "summary"
        self.router.internal_models_by_cost = [internal]

        long_text = "B" * 5000
        await self.router.summarize(
            "denial", long_text, use_external=False, max_input_chars=100
        )

        prompt = internal._infer_no_context.call_args.kwargs.get("prompt", "")
        self.assertIn("B" * 100, prompt)
        self.assertNotIn("B" * 101, prompt)

    async def async_test_no_abstract_never_sends_a_contentless_retry(self):
        """With abstract=None the old abstract-only retry had NO source text at
        all -- just the instruction. A model answers that with a refusal or an
        invention rather than failing, and for denial summarization that gets
        cached and substituted for the user's actual letter."""
        internal = AsyncMock(spec=RemoteModelLike)
        internal._infer_no_context.return_value = None  # force the retry path
        self.router.internal_models_by_cost = [internal]

        await self.router.summarize("denial letter", "the denial text", abstract=None)

        # Exactly one attempt, and it carried the source text.
        self.assertEqual(internal._infer_no_context.call_count, 1)
        for call in internal._infer_no_context.call_args_list:
            self.assertIn("the denial text", call.kwargs.get("prompt", ""))

    def test_no_abstract_never_sends_a_contentless_retry(self):
        asyncio.run(self.async_test_no_abstract_never_sends_a_contentless_retry())

    async def async_test_degenerate_result_falls_through_to_next_model(self):
        """A blank/trivial answer is a failure, not a summary: callers subsitute
        it for the source text, so returning "   " would make it the thing we
        summarized FROM."""
        blank = AsyncMock(spec=RemoteModelLike)
        blank._infer_no_context.return_value = "   "
        good = AsyncMock(spec=RemoteModelLike)
        good._infer_no_context.return_value = "A real summary of the denial."
        # Equal quality, so the strongest-first sort keeps this order (and
        # bare mocks can't be compared at all).
        blank.quality.return_value = good.quality.return_value = 200
        self.router.internal_models_by_cost = [blank, good]

        result = await self.router.summarize("denial", "text", use_external=False)

        # Both must have been tried: without these the test also passes if the
        # router never called `blank` at all, which proves nothing about the
        # fall-through.
        blank._infer_no_context.assert_awaited_once()
        good._infer_no_context.assert_awaited_once()
        self.assertEqual(result, "A real summary of the denial.")

    def test_degenerate_result_falls_through_to_next_model(self):
        asyncio.run(self.async_test_degenerate_result_falls_through_to_next_model())

    async def async_test_one_raising_backend_does_not_skip_the_rest(self):
        """Subclasses with _propagate_http_errors re-raise unexpected statuses;
        without a per-model guard one 500 skipped the whole fallback chain."""
        boom = AsyncMock(spec=RemoteModelLike)
        boom._infer_no_context.side_effect = RuntimeError("500 from provider")
        good = AsyncMock(spec=RemoteModelLike)
        good._infer_no_context.return_value = "A real summary of the denial."
        # Equal quality, so the strongest-first sort keeps this order.
        boom.quality.return_value = good.quality.return_value = 200
        self.router.internal_models_by_cost = [boom, good]

        result = await self.router.summarize("denial", "text", use_external=False)

        # The raising model must actually have been reached, or this asserts
        # nothing about surviving a 500 mid-chain.
        boom._infer_no_context.assert_awaited_once()
        good._infer_no_context.assert_awaited_once()
        self.assertEqual(result, "A real summary of the denial.")

    def test_one_raising_backend_does_not_skip_the_rest(self):
        asyncio.run(self.async_test_one_raising_backend_does_not_skip_the_rest())

    def test_max_input_chars_caps_source_text(self):
        asyncio.run(self.async_test_max_input_chars_caps_source_text())


class TestMLRouterSummarizeBackends(unittest.TestCase):
    """summarize_backends() is the order summarize() walks: our strongest
    healthy general-purpose internal first, Gemma only as the fallback. A
    staff page reads it, so it must never call a model."""

    def setUp(self):
        self.router = MLRouter()
        install_models(self.router, [])
        # Production's shape, in cost order: legacy, NEW, ALPHA.
        self.legacy = make_routed_mock(101, general=False, name="legacy")
        self.new = make_routed_mock(200, name="new")
        self.alpha = make_routed_mock(210, name="alpha")
        self.gemma = make_routed_mock(80, external=True, name="gemma")

    def _install_production(self):
        install_models(
            self.router, [self.legacy, self.new, self.alpha], {GEMMA: [self.gemma]}
        )

    def test_production_puts_the_strongest_internal_first(self):
        self._install_production()

        self.assertEqual(
            self.router.summarize_backends(use_external=True),
            [self.alpha, self.new, self.gemma],
        )
        self.assertEqual(
            self.router.summarize_backends(use_external=False),
            [self.alpha, self.new],
        )

    def test_deepinfra_only_deployment_lists_gemma(self):
        install_models(self.router, [], {GEMMA: [self.gemma]})

        self.assertEqual(
            self.router.summarize_backends(use_external=True), [self.gemma]
        )
        self.assertEqual(self.router.summarize_backends(use_external=False), [])

    def test_appeal_only_internal_goes_after_gemma(self):
        install_models(self.router, [self.legacy], {GEMMA: [self.gemma]})

        self.assertEqual(
            self.router.summarize_backends(use_external=True),
            [self.gemma, self.legacy],
        )

    def test_marked_down_internals_are_left_out_beside_gemma(self):
        self.new.is_available.return_value = False
        self.alpha.is_available.return_value = False
        install_models(self.router, [self.new, self.alpha], {GEMMA: [self.gemma]})

        result = self.router.summarize_backends(use_external=True)

        self.assertEqual(result, [self.gemma])

    def test_marked_down_internals_are_the_last_resort_without_gemma(self):
        """With Gemma down too, ours are all there is: they fail open."""
        self.new.is_available.return_value = False
        self.alpha.is_available.return_value = False
        self.gemma.is_available.return_value = False
        install_models(self.router, [self.new, self.alpha], {GEMMA: [self.gemma]})

        result = self.router.summarize_backends(use_external=True)

        self.assertCountEqual(result, [self.new, self.alpha])

    def test_a_healthy_internal_leads_when_the_stronger_one_is_down(self):
        self.alpha.is_available.return_value = False
        self._install_production()

        self.assertEqual(
            self.router.summarize_backends(use_external=True), [self.new, self.gemma]
        )

    def test_a_down_gemma_is_left_out(self):
        self.gemma.is_available.return_value = False
        self._install_production()

        self.assertEqual(
            self.router.summarize_backends(use_external=True), [self.alpha, self.new]
        )

    def test_use_external_false_never_lists_an_external(self):
        """Including the last-resort branch, where every internal is down and
        Gemma is the only healthy model registered."""
        for label, down in (
            ("all healthy", ()),
            ("general internals down", (self.new, self.alpha)),
            ("every internal down", (self.legacy, self.new, self.alpha)),
        ):
            with self.subTest(label):
                for model in (self.legacy, self.new, self.alpha):
                    model.is_available.return_value = model not in down
                self._install_production()

                listed = self.router.summarize_backends(use_external=False)

                self.assertTrue(listed)
                self.assertEqual([m for m in listed if m.external], [])

    def test_never_calls_a_model(self):
        self._install_production()

        self.router.summarize_backends(use_external=True)

        self.assertFalse(inspect.iscoroutinefunction(MLRouter.summarize_backends))
        cheap = {"quality", "supports_general_instructions", "is_available"}
        for model in (self.legacy, self.new, self.alpha, self.gemma):
            self.assertLessEqual({c[0] for c in model.method_calls}, cheap)

    def test_reads_the_cached_health_sweep_and_never_infers(self):
        """Our own vLLM backends and DeepInfra have no live health signal
        (``health_checked_live`` is False), so the order comes from the last
        cached health sweep: an internal it marked down is left out while
        Gemma can answer.
        No inference method is ever called or awaited. On a real pod the
        first read may also start the background sweep, as any routed request
        does; ``model_ok`` is patched here, so none starts."""
        from fighthealthinsurance.ml.health_status import health_status

        cheap = {"quality", "supports_general_instructions", "is_available"}
        for label, alpha_ok in (("sweep says up", True), ("sweep says down", False)):
            with self.subTest(label):
                alpha = make_routed_mock(210, name="alpha")
                gemma = make_routed_mock(80, external=True, name="gemma")
                # Left False, as on the real backends.
                alpha.health_checked_live = gemma.health_checked_live = False
                install_models(self.router, [alpha], {GEMMA: [gemma]})

                with patch.object(
                    health_status,
                    "model_ok",
                    side_effect=lambda m, _alpha=alpha, _ok=alpha_ok: (
                        _ok if m is _alpha else True
                    ),
                ) as model_ok:
                    listed = self.router.summarize_backends(use_external=True)

                # is_available() is True either way, so only the cached sweep
                # result can have moved alpha.
                self.assertEqual(listed, [alpha, gemma] if alpha_ok else [gemma])
                model_ok.assert_any_call(alpha)
                model_ok.assert_any_call(gemma)
                for model in (alpha, gemma):
                    self.assertLessEqual({c[0] for c in model.method_calls}, cheap)
                    model._infer_no_context.assert_not_awaited()
                    model._infer.assert_not_awaited()

    def test_the_generalist_is_a_model_deepinfra_registers(self):
        """If DeepInfra drops the name, the fallback silently disappears."""
        self.assertIn(GEMMA, {d.name for d in DeepInfra.models()})
        self.assertEqual(_EXTERNAL_GENERALIST, GEMMA)


class TestMLRouterFullQABackends(unittest.TestCase):
    """full_qa_backends() keeps the strongest three internals, and adds Gemma
    only when none of them is a healthy general-purpose model."""

    def setUp(self):
        self.router = MLRouter()
        install_models(self.router, [])
        self.legacy = make_routed_mock(101, general=False, name="legacy")
        self.new = make_routed_mock(200, name="new")
        self.alpha = make_routed_mock(210, name="alpha")
        self.gemma = make_routed_mock(80, external=True, name="gemma")
        self.sonar = make_routed_mock(100, external=True, name="sonar")
        self.externals = {GEMMA: [self.gemma], "sonar": [self.sonar]}

    def test_a_healthy_internal_keeps_gemma_out(self):
        install_models(self.router, [self.legacy, self.new, self.alpha], self.externals)

        # Sonar stays in the fan-out as before.
        self.assertEqual(
            self.router.full_qa_backends(use_external=True),
            [self.alpha, self.new, self.sonar],
        )

    def test_gemma_stands_in_when_the_internals_are_down(self):
        """The internals marked down are left out beside the outside models
        that can answer: the fan-out waits on every task it starts."""
        self.new.is_available.return_value = False
        self.alpha.is_available.return_value = False
        install_models(self.router, [self.new, self.alpha], self.externals)

        self.assertEqual(
            self.router.full_qa_backends(use_external=True),
            [self.gemma, self.sonar],
        )

    def test_down_internals_fail_open_when_no_outside_model_is_up(self):
        self.new.is_available.return_value = False
        self.alpha.is_available.return_value = False
        self.gemma.is_available.return_value = False
        self.sonar.is_available.return_value = False
        install_models(self.router, [self.new, self.alpha], self.externals)

        self.assertEqual(
            self.router.full_qa_backends(use_external=True), [self.alpha, self.new]
        )

    def test_gemma_replaces_an_appeal_only_internal(self):
        """The appeal fine-tune answers a question with digit soup: beside
        outside models that can answer, it would only hold the fan-out
        open (and log that it was falling back to it)."""
        install_models(self.router, [self.legacy], self.externals)

        self.assertEqual(
            self.router.full_qa_backends(use_external=True),
            [self.gemma, self.sonar],
        )

    def test_an_appeal_only_internal_is_left_out_beside_sonar_alone(self):
        """Gemma down: Perplexity is still an outside model that answers."""
        self.gemma.is_available.return_value = False
        install_models(self.router, [self.legacy], self.externals)

        self.assertEqual(
            self.router.full_qa_backends(use_external=True), [self.sonar]
        )

    def test_an_appeal_only_internal_is_the_last_resort_without_outside_models(
        self,
    ):
        install_models(self.router, [self.legacy], self.externals)

        self.assertEqual(
            self.router.full_qa_backends(use_external=False), [self.legacy]
        )

    def test_partial_qa_leaves_out_an_appeal_only_internal_when_not_failing_open(
        self,
    ):
        install_models(self.router, [self.legacy], self.externals)

        self.assertEqual(self.router.partial_qa_backends(fail_open=False), [])

    def test_partial_qa_falls_back_to_an_appeal_only_internal_by_default(self):
        install_models(self.router, [self.legacy], self.externals)

        self.assertEqual(self.router.partial_qa_backends(), [self.legacy])

    def test_four_internals_keep_the_strongest_three(self):
        # Cost order; slicing before sorting would keep 150, 200 and 120.
        internals = [make_routed_mock(q) for q in (150, 200, 120, 210)]
        install_models(self.router, internals, self.externals)

        result = self.router.full_qa_backends(use_external=False)

        self.assertEqual([m.quality() for m in result], [210, 200, 150])

    def test_use_external_false_never_returns_an_external(self):
        """Including the branch that would add Gemma: every internal down, or
        only the appeal-only one left."""
        for label, internals, down in (
            ("all healthy", [self.legacy, self.new, self.alpha], ()),
            ("general internals down", [self.new, self.alpha], (self.new, self.alpha)),
            ("appeal-only left", [self.legacy], ()),
            ("no internals", [], ()),
        ):
            with self.subTest(label):
                for model in (self.legacy, self.new, self.alpha):
                    model.is_available.return_value = model not in down
                install_models(self.router, internals, self.externals)

                result = self.router.full_qa_backends(use_external=False)

                self.assertEqual([m for m in result if m.external], [])


class TestMLRouterSynthesisBackends(unittest.TestCase):
    """synthesis_backends() hands synthesize_appeals its two pools: our own
    instruction-following models, and the hosted ones that compete with them.

    From the 2026-10-31 log: fhi-legacy, asked to merge three drafts,
    answered "0.000"; the newer internal model was not served; nothing
    else was asked, and the user got no merged letter.
    """

    def setUp(self):
        self.router = MLRouter()
        install_models(self.router, [])
        self.legacy = make_routed_mock(101, general=False, name="legacy")
        self.new = make_routed_mock(200, name="new")
        self.alpha = make_routed_mock(210, name="alpha")
        self.gemma = make_routed_mock(80, external=True, name="gemma")
        self.claude = make_routed_mock(210, external=True, name="claude")
        self.sonar = make_routed_mock(100, external=True, name="sonar")
        self.externals = {
            GEMMA: [self.gemma],
            "claude": [self.claude],
            "sonar": [self.sonar],
        }

    def test_the_appeal_only_fine_tune_is_never_asked(self):
        install_models(self.router, [self.legacy, self.new], self.externals)

        ours, hosted = self.router.synthesis_backends(use_external=False)

        self.assertEqual((ours, hosted), ([self.new], []))

    def test_no_fallback_to_the_fine_tune_when_it_is_all_we_have(self):
        """Unlike the chat and QA pools, which fail open to it: it answers
        the synthesis prompt with a stray number, and the drafts it was to
        merge are delivered as they are."""
        install_models(self.router, [self.legacy], self.externals)

        self.assertEqual(self.router.synthesis_backends(use_external=False), ([], []))
        self.assertEqual(
            self.router.synthesis_backends(use_external=True),
            ([], [self.claude, self.sonar, self.gemma]),
        )

    def test_ours_are_strongest_first(self):
        install_models(self.router, [self.new, self.alpha], self.externals)

        ours, _hosted = self.router.synthesis_backends(use_external=True)

        self.assertEqual(ours, [self.alpha, self.new])

    def test_hosted_models_only_with_consent_and_the_best_three(self):
        extra = make_routed_mock(70, external=True, name="extra")
        install_models(self.router, [self.new], {**self.externals, "extra": [extra]})

        self.assertEqual(self.router.synthesis_backends(use_external=False)[1], [])
        # Best quality first, as for the drafts.
        self.assertEqual(
            self.router.synthesis_backends(use_external=True)[1],
            [self.claude, self.sonar, self.gemma],
        )

    def test_a_hosted_model_marked_down_is_not_asked(self):
        self.claude.is_available.return_value = False
        install_models(self.router, [self.new], self.externals)

        self.assertEqual(
            self.router.synthesis_backends(use_external=True)[1],
            [self.sonar, self.gemma],
        )

    def test_down_internals_give_way_to_hosted_models(self):
        """Beside a hosted model that can answer, an internal the sweep marked
        down would only hold the race open for its full timeout."""
        self.new.is_available.return_value = False
        install_models(self.router, [self.new], self.externals)

        self.assertEqual(
            self.router.synthesis_backends(use_external=True),
            ([], [self.claude, self.sonar, self.gemma]),
        )

    def test_down_internals_fail_open_without_hosted_models(self):
        self.new.is_available.return_value = False
        install_models(self.router, [self.new], self.externals)

        self.assertEqual(
            self.router.synthesis_backends(use_external=False), ([self.new], [])
        )

    def test_forced_models_are_the_only_ones_asked(self):
        install_models(self.router, [self.legacy, self.new], self.externals)
        self.router.models_by_name["new"] = [self.new]

        with patch.dict(os.environ, {"FORCE_MODEL": "new"}):
            self.assertEqual(
                self.router.synthesis_backends(use_external=True), ([self.new], [])
            )


class TestMLRouterSummarizeChatHistory(unittest.TestCase):
    """Tests for MLRouter.summarize_chat_history method."""

    def setUp(self):
        """Set up test fixtures."""
        self.router = MLRouter()
        # Explicitly empty pool; see TestMLRouterSummarize.setUp.
        self.router.models_by_name = {}
        self.router.internal_models_by_cost = []
        self.router.external_models_by_cost = []

    async def async_test_summarize_chat_history_short_history(self):
        """Test that short history returns None without summarization."""
        # History with fewer messages than max_messages
        short_history = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there!"},
            {"role": "user", "content": "Can you help me?"},
        ]

        result = await self.router.summarize_chat_history(
            history=short_history, max_messages=10
        )

        # Should return None since history is shorter than max_messages
        self.assertIsNone(result)

    def test_summarize_chat_history_short_history(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_short_history())

    async def async_test_summarize_chat_history_empty_history(self):
        """Test that empty history returns None."""
        result = await self.router.summarize_chat_history(history=[], max_messages=10)

        self.assertIsNone(result)

    def test_summarize_chat_history_empty_history(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_empty_history())

    async def async_test_summarize_chat_history_exactly_max_messages(self):
        """Test that history with exactly max_messages returns None."""
        history = [{"role": "user", "content": f"Message {i}"} for i in range(10)]

        result = await self.router.summarize_chat_history(
            history=history, max_messages=10
        )

        # Should return None since history length equals max_messages
        self.assertIsNone(result)

    def test_summarize_chat_history_exactly_max_messages(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_exactly_max_messages())

    async def async_test_summarize_chat_history_long_history(self):
        """Test that long history gets summarized."""
        # Create history longer than max_messages
        history = [{"role": "user", "content": f"Message {i}"} for i in range(15)]

        # Create a mock model that returns a summary
        mock_model = AsyncMock(spec=RemoteModelLike)
        mock_model._infer_no_context.return_value = (
            "This is a summary of the conversation"
        )

        self.router.internal_models_by_cost = [mock_model]

        result = await self.router.summarize_chat_history(
            history=history, max_messages=10
        )

        # Should return the summary
        self.assertIsNotNone(result)
        self.assertEqual(result, "This is a summary of the conversation")
        # Verify _infer_no_context was called
        mock_model._infer_no_context.assert_called_once()

    def test_summarize_chat_history_long_history(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_long_history())

    async def async_test_summarize_chat_history_empty_content(self):
        """Test handling of messages with empty content."""
        history = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": ""},  # Empty content
            {"role": "user", "content": "Are you there?"},
            {"role": "assistant", "content": ""},  # Empty content
        ] * 4  # Make it long enough to trigger summarization

        # Create a mock model
        mock_model = AsyncMock(spec=RemoteModelLike)
        mock_model._infer_no_context.return_value = "Summary of non-empty messages"

        self.router.internal_models_by_cost = [mock_model]

        result = await self.router.summarize_chat_history(
            history=history, max_messages=5
        )

        # Should still return a summary, skipping empty content
        self.assertIsNotNone(result)

    def test_summarize_chat_history_empty_content(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_empty_content())

    async def async_test_summarize_chat_history_truncates_long_messages(self):
        """Test that very long messages are truncated."""
        # Create a message with very long content (>500 chars)
        long_content = "A" * 600
        history = [
            {"role": "user", "content": long_content},
            {"role": "assistant", "content": "Short response"},
        ] * 8  # Make it long enough to trigger summarization

        # Create a mock model
        mock_model = AsyncMock(spec=RemoteModelLike)
        mock_model._infer_no_context.return_value = "Summary with truncated messages"

        self.router.internal_models_by_cost = [mock_model]

        result = await self.router.summarize_chat_history(
            history=history, max_messages=5
        )

        # Verify the prompt passed to the model contains truncated content
        call_args = mock_model._infer_no_context.call_args
        prompt = call_args.kwargs.get("prompt", "")

        # Should contain the truncation indicator
        self.assertIn("...", prompt)
        # Should not contain the full 600 characters
        self.assertNotIn("A" * 600, prompt)

    def test_summarize_chat_history_truncates_long_messages(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_truncates_long_messages())

    async def async_test_summarize_chat_history_model_failure(self):
        """Test that model failure returns None."""
        history = [{"role": "user", "content": f"Message {i}"} for i in range(15)]

        # Create a mock model that raises an exception
        mock_model = AsyncMock(spec=RemoteModelLike)
        mock_model._infer_no_context.side_effect = Exception("Model error")

        self.router.internal_models_by_cost = [mock_model]

        result = await self.router.summarize_chat_history(
            history=history, max_messages=10
        )

        # Should return None when model fails
        self.assertIsNone(result)

    def test_summarize_chat_history_model_failure(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_model_failure())

    async def async_test_summarize_chat_history_multiple_model_failures(self):
        """Test that tries multiple models when first fails."""
        history = [{"role": "user", "content": f"Message {i}"} for i in range(15)]

        # First model fails, second succeeds
        mock_model1 = AsyncMock(spec=RemoteModelLike)
        mock_model1._infer_no_context.side_effect = Exception("Model 1 error")

        mock_model2 = AsyncMock(spec=RemoteModelLike)
        mock_model2._infer_no_context.return_value = "Summary from model 2"

        self.router.internal_models_by_cost = [mock_model1, mock_model2]

        result = await self.router.summarize_chat_history(
            history=history, max_messages=10
        )

        # Should return summary from second model
        self.assertEqual(result, "Summary from model 2")
        # Both models should have been tried
        mock_model1._infer_no_context.assert_called_once()
        mock_model2._infer_no_context.assert_called_once()

    def test_summarize_chat_history_multiple_model_failures(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_multiple_model_failures())

    async def async_test_summarize_chat_history_short_summary_rejected(self):
        """Test that very short summaries (<=10 chars) are rejected."""
        history = [{"role": "user", "content": f"Message {i}"} for i in range(15)]

        # First model returns too short summary, second returns good one
        mock_model1 = AsyncMock(spec=RemoteModelLike)
        mock_model1._infer_no_context.return_value = "Short"  # 5 chars

        mock_model2 = AsyncMock(spec=RemoteModelLike)
        mock_model2._infer_no_context.return_value = "This is a proper summary"

        self.router.internal_models_by_cost = [mock_model1, mock_model2]

        result = await self.router.summarize_chat_history(
            history=history, max_messages=10
        )

        # Should use second model's summary since first was too short
        self.assertEqual(result, "This is a proper summary")

    def test_summarize_chat_history_short_summary_rejected(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_short_summary_rejected())

    async def async_test_summarize_chat_history_all_empty_content(self):
        """Test that history with all empty content returns None."""
        history = [
            {"role": "user", "content": ""},
            {"role": "assistant", "content": ""},
        ] * 8

        result = await self.router.summarize_chat_history(
            history=history, max_messages=5
        )

        # Should return None when all content is empty
        self.assertIsNone(result)

    def test_summarize_chat_history_all_empty_content(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_all_empty_content())

    async def async_test_summarize_chat_history_missing_keys(self):
        """Test handling of messages with missing role or content keys."""
        history = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant"},  # Missing content
            {"content": "Message without role"},  # Missing role
            {"role": "user", "content": "Another message"},
        ] * 4

        # Create a mock model
        mock_model = AsyncMock(spec=RemoteModelLike)
        mock_model._infer_no_context.return_value = "Summary despite missing keys"

        self.router.internal_models_by_cost = [mock_model]

        result = await self.router.summarize_chat_history(
            history=history, max_messages=5
        )

        # Should handle missing keys gracefully
        self.assertIsNotNone(result)

    def test_summarize_chat_history_missing_keys(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_missing_keys())

    async def async_test_summarize_chat_history_uses_correct_system_prompt(self):
        """Test that summarization uses appropriate system prompt."""
        history = [{"role": "user", "content": f"Message {i}"} for i in range(15)]

        mock_model = AsyncMock(spec=RemoteModelLike)
        mock_model._infer_no_context.return_value = "Test summary"

        self.router.internal_models_by_cost = [mock_model]

        await self.router.summarize_chat_history(history=history, max_messages=10)

        # Verify the system prompt contains relevant keywords
        call_args = mock_model._infer_no_context.call_args
        system_prompts = call_args.kwargs.get("system_prompts", [])

        self.assertTrue(len(system_prompts) > 0)
        system_prompt = system_prompts[0]
        # Check for keywords related to health insurance
        self.assertIn("health insurance", system_prompt.lower())

    def test_summarize_chat_history_uses_correct_system_prompt(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_uses_correct_system_prompt())

    async def async_test_summarize_chat_history_only_summarizes_older_messages(self):
        """Test that only older messages are summarized, keeping recent ones."""
        history = [
            {"role": "user", "content": f"Old message {i}"} for i in range(8)
        ] + [{"role": "user", "content": f"Recent message {i}"} for i in range(5)]

        mock_model = AsyncMock(spec=RemoteModelLike)
        mock_model._infer_no_context.return_value = "Summary"

        self.router.internal_models_by_cost = [mock_model]

        await self.router.summarize_chat_history(history=history, max_messages=5)

        # Verify only older messages are in the prompt
        call_args = mock_model._infer_no_context.call_args
        prompt = call_args.kwargs.get("prompt", "")

        # Should contain old messages
        self.assertIn("Old message", prompt)
        # Should not contain recent messages (they should be kept unsummarized)
        self.assertNotIn("Recent message", prompt)

    def test_summarize_chat_history_only_summarizes_older_messages(self):
        """Run the async test using asyncio."""
        asyncio.run(
            self.async_test_summarize_chat_history_only_summarizes_older_messages()
        )

    async def async_test_summarize_chat_history_max_messages_zero(self):
        """Test summarize_chat_history with max_messages=0 summarizes all messages."""
        # Create mock model
        mock_model = MagicMock(spec=RemoteModelLike)
        mock_model._infer_no_context = AsyncMock(return_value="Summary of all messages")
        self.router.internal_models_by_cost = [mock_model]

        history = [
            {"role": "user", "content": "Message 1"},
            {"role": "assistant", "content": "Reply 1"},
            {"role": "user", "content": "Message 2"},
            {"role": "assistant", "content": "Reply 2"},
        ]
        result = await self.router.summarize_chat_history(
            history=history, max_messages=0
        )

        self.assertEqual(result, "Summary of all messages")
        # Verify model was called
        mock_model._infer_no_context.assert_called_once()
        # All messages should be in the prompt
        call_args = mock_model._infer_no_context.call_args
        prompt = call_args.kwargs.get("prompt", "")
        self.assertIn("Message 1", prompt)
        self.assertIn("Reply 1", prompt)
        self.assertIn("Message 2", prompt)
        self.assertIn("Reply 2", prompt)

    def test_summarize_chat_history_max_messages_zero(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_max_messages_zero())

    async def async_test_summarize_chat_history_role_normalization(self):
        """Test that 'agent' and 'system' roles are normalized to 'assistant'."""
        # Create mock model
        mock_model = MagicMock(spec=RemoteModelLike)
        mock_model._infer_no_context = AsyncMock(
            return_value="Summary with normalized roles"
        )
        self.router.internal_models_by_cost = [mock_model]

        history = [
            {"role": "user", "content": "Hello"},
            {"role": "agent", "content": "I'm an agent"},
            {"role": "system", "content": "System message"},
            {"role": "assistant", "content": "I'm an assistant"},
        ]
        result = await self.router.summarize_chat_history(
            history=history, max_messages=0
        )

        self.assertEqual(result, "Summary with normalized roles")
        # Verify model was called
        mock_model._infer_no_context.assert_called_once()
        # Check the prompt contains normalized roles
        call_args = mock_model._infer_no_context.call_args
        prompt = call_args.kwargs.get("prompt", "")
        # All assistant-like roles should be normalized
        self.assertIn("assistant:", prompt.lower())

    def test_summarize_chat_history_role_normalization(self):
        """Run the async test using asyncio."""
        asyncio.run(self.async_test_summarize_chat_history_role_normalization())

    async def async_test_summarize_chat_history_consecutive_same_role_merged(self):
        """Test that consecutive messages with the same role are merged."""
        # Create mock model
        mock_model = MagicMock(spec=RemoteModelLike)
        mock_model._infer_no_context = AsyncMock(return_value="Merged summary")
        self.router.internal_models_by_cost = [mock_model]

        history = [
            {"role": "user", "content": "Message A"},
            {"role": "user", "content": "Message B"},
            {"role": "assistant", "content": "Reply 1"},
            {"role": "assistant", "content": "Reply 2"},
        ]
        result = await self.router.summarize_chat_history(
            history=history, max_messages=0
        )

        self.assertEqual(result, "Merged summary")
        # Verify model was called
        mock_model._infer_no_context.assert_called_once()
        call_args = mock_model._infer_no_context.call_args
        prompt = call_args.kwargs.get("prompt", "")
        # Both user messages should be present (merged)
        self.assertIn("Message A", prompt)
        self.assertIn("Message B", prompt)
        # Both replies should be present (merged)
        self.assertIn("Reply 1", prompt)
        self.assertIn("Reply 2", prompt)

    def test_summarize_chat_history_consecutive_same_role_merged(self):
        """Run the async test using asyncio."""
        asyncio.run(
            self.async_test_summarize_chat_history_consecutive_same_role_merged()
        )


NEMOTRON = "nvidia/NVIDIA-Nemotron-3.5-Super-VL"


class TestNemotronLeadsOutsideWriters(unittest.TestCase):
    """Nemotron 3.5 Super, chosen from the October letter eval, is the first
    outside model asked, with cost still deciding between equals."""

    def _router(self, env: dict[str, str]) -> MLRouter:
        with patch.object(ml_models, "get_env_variable", side_effect=env.get):
            return MLRouter()

    def _best(self, router: MLRouter, limit: int = 3) -> list[str]:
        # DeepInfra has no live signal, so the sweep cache is read: say up.
        with patch(
            "fighthealthinsurance.ml.health_status.health_status.model_ok",
            return_value=True,
        ):
            return [m.model for m in router.best_external_models(limit=limit)]

    def test_deepinfra_registers_prices_and_caps_it(self):
        self.assertIn(NEMOTRON, {d.name for d in DeepInfra.models()})
        # Unpriced, it would be charged at the high fallback rate.
        self.assertIn(NEMOTRON, spend.DEEPINFRA_USD_PER_MTOK)
        with patch.object(ml_models, "get_env_variable", return_value="test-key"):
            backend = DeepInfra(model=NEMOTRON)
        extras = backend._request_extras(NEMOTRON)
        # It reasons first and the cap counts the reasoning, so a short cap
        # brings a letter back empty.
        self.assertGreaterEqual(extras["max_tokens"], 8192)
        # DeepInfra refuses a request that turns thinking off.
        self.assertNotIn("chat_template_kwargs", extras)
        self.assertEqual(backend.max_len, 260000)

    def test_other_deepinfra_models_keep_their_request_extras(self):
        with patch.object(ml_models, "get_env_variable", return_value="test-key"):
            gemma = DeepInfra(model=GEMMA)
            kimi = DeepInfra(model="moonshotai/Kimi-K3")
        self.assertEqual(gemma._request_extras(GEMMA), {})
        self.assertEqual(
            kimi._request_extras("moonshotai/Kimi-K3"), {"max_tokens": 3000}
        )

    def test_it_leads_the_deepinfra_writers(self):
        router = self._router({"DEEPINFRA_API": "test-key"})
        self.assertEqual(
            self._best(router),
            [NEMOTRON, "deepseek-ai/DeepSeek-V4-Pro-0813", GEMMA],
        )

    def test_it_ties_the_frontier_tier_and_cost_breaks_the_tie(self):
        router = self._router({"DEEPINFRA_API": "test-key"})
        nemotron = router.models_by_name[NEMOTRON][0]
        # Hosted models at the frontier and premium tiers' qualities, in the
        # cost order the router keeps (Nemotron is the cheapest of the three).
        premium = make_external_mock(quality=98)
        frontier = make_external_mock(quality=100)
        router.external_models_by_cost = [nemotron, premium, frontier]
        with patch(
            "fighthealthinsurance.ml.health_status.health_status.model_ok",
            return_value=True,
        ):
            best = router.best_external_models(limit=3)
        # Equal to the frontier tier, so the cheaper one goes first.
        self.assertEqual(best, [nemotron, frontier, premium])


class TestFireworksFineTune(unittest.TestCase):
    """Our fine-tune hosted on Fireworks: external, and under its own name."""

    ENV = {
        "FIREWORKS_API_KEY": "test-key",
        "FIREWORKS_FHI_MODEL": "accounts/test/models/test-tune",
    }

    def test_fireworks_fine_tune_is_external(self):
        with patch.dict("os.environ", self.ENV):
            model = ml_models.FireworksFineTune(model="accounts/test/models/test-tune")
        self.assertTrue(model.external)

    def test_fireworks_fine_tune_ranks_below_internal_models(self):
        with patch.dict("os.environ", self.ENV):
            model = ml_models.FireworksFineTune(model="accounts/test/models/test-tune")
        self.assertLess(model.quality(), 101)

    def test_fireworks_fine_tune_is_named_for_its_host_by_default(self):
        with patch.dict("os.environ", self.ENV):
            names = [d.name for d in ml_models.FireworksFineTune.models()]
        self.assertEqual(names, ["fireworks/fhiv0.9"])

    def test_fireworks_fine_tune_name_follows_its_setting(self):
        with patch.dict(
            "os.environ", {**self.ENV, "FIREWORKS_FHI_MODEL_NAME": "fhi-other"}
        ):
            names = [d.name for d in ml_models.FireworksFineTune.models()]
        self.assertEqual(names, ["fhi-other"])

    def test_fireworks_fine_tune_registers_nothing_without_a_model(self):
        with patch.dict("os.environ", {"FIREWORKS_API_KEY": "test-key"}):
            self.assertEqual(ml_models.FireworksFineTune.models(), [])

    def test_fireworks_key_alone_is_missing_credentials(self):
        with patch.dict("os.environ", {"FIREWORKS_API_KEY": "test-key"}):
            status, _ = ml_models.FireworksFineTune.config_status()
        self.assertEqual(status, "missing_credentials")


class TestFineTuneOnOurOwnGpu(unittest.TestCase):
    """The fine-tune on our vLLM beside Fireworks' copy, and the base model
    the same server offers the arena."""

    BASE = "muse-glimmer-30b-nvfp4"

    def setUp(self):
        env = {**TestFireworksFineTune.ENV, "FINE_TUNE_HEALTH_BACKEND_HOST": "gpu"}
        with patch.dict("os.environ", env):
            self.router = MLRouter()

    def test_our_copy_is_internal(self):
        [ours] = self.router.models_by_name["fhiv0.9"]
        self.assertIn(ours, self.router.internal_models_by_cost)

    def test_fireworks_copy_stays_available_as_external(self):
        [remote] = self.router.models_by_name["fireworks/fhiv0.9"]
        self.assertIn(remote, self.router.external_models_by_cost)

    def test_our_copy_calls_the_fine_tune_server(self):
        [ours] = self.router.models_by_name["fhiv0.9"]
        self.assertEqual((ours.api_base, ours.model), ("http://gpu:8001/v1", "fhiv0.9"))

    def test_base_model_is_offered_to_the_arena(self):
        self.assertIn(self.BASE, self.router.chat_outside_models_by_name)

    def test_base_model_joins_no_general_pool(self):
        self.assertNotIn(self.BASE, self.router.models_by_name)
        self.assertNotIn(self.BASE, [str(m) for m in self.router.all_models_by_cost])

    def test_base_model_is_refused_to_chat_even_when_named(self):
        self.assertEqual(self.router.chat_outside_models([self.BASE]), [])

    def test_base_model_is_not_gated_by_the_remote_allow_list(self):
        env = {
            **TestFireworksFineTune.ENV,
            "FINE_TUNE_HEALTH_BACKEND_HOST": "gpu",
            "ENABLED_REMOTE_MODELS": "some/other-model",
        }
        with patch.dict("os.environ", env):
            router = MLRouter()
        self.assertIn(self.BASE, router.chat_outside_models_by_name)

    def test_nothing_registers_without_a_host(self):
        router = MLRouter()
        self.assertNotIn("fhiv0.9", router.models_by_name)
        self.assertNotIn(self.BASE, router.chat_outside_models_by_name)


class TestNameIsInternalOrExternal(unittest.TestCase):
    """A name never holds both an internal and an external backend: calls go
    by name, and an opted-out person's call must not reach an outside one."""

    def _router_with(self, descriptions):
        class FakeBackend:
            @classmethod
            def models(cls):
                return descriptions

        with patch(
            "fighthealthinsurance.ml.ml_router.candidate_model_backends",
            [FakeBackend],
        ):
            return MLRouter()

    def _shared_name_router(self):
        self.ours = make_routed_mock(150)
        self.outside = make_routed_mock(100, external=True)
        self.outside.context_only = False
        self.ours.context_only = False
        return self._router_with(
            [
                ModelDescription(
                    cost=3, name="fhiv0.9", internal_name="a", model=self.ours
                ),
                ModelDescription(
                    cost=1, name="fhiv0.9", internal_name="b", model=self.outside
                ),
            ]
        )

    def test_shared_name_keeps_only_the_internal_backend(self):
        router = self._shared_name_router()
        self.assertEqual(router.models_by_name["fhiv0.9"], [self.ours])

    def test_shared_name_external_backend_leaves_the_pools(self):
        router = self._shared_name_router()
        self.assertNotIn(self.outside, router.all_models_by_cost)
        self.assertNotIn(self.outside, router.external_models_by_cost)

    def test_external_fhi_named_backend_never_leads_chat(self):
        router = self._router_with([])
        outside = make_routed_mock(300, external=True)
        router.models_by_name = {"fhi-hosted": [outside]}
        self.assertEqual(router._chat_lead(), [])
