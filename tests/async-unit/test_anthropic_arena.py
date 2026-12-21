"""AnthropicArena: Claude Opus 5.5 on our own Anthropic key, for the Appeal
Arena only. No network: the router is built against a fake environment, and
nothing is inferred.
"""

from unittest.mock import patch

import pytest

from fighthealthinsurance.ml import ml_models
from fighthealthinsurance.ml.ml_models import AnthropicArena
from fighthealthinsurance.ml.ml_router import MLRouter

OPUS = "anthropic-arena/claude-opus-5-5"


@pytest.fixture
def router():
    """A router built with only ANTHROPIC_API_KEY set (to a fake key)."""
    values = {"ANTHROPIC_API_KEY": "sk-ant-test"}
    with patch.object(ml_models, "get_env_variable", side_effect=values.get):
        yield MLRouter()


def test_opus_is_registered_for_the_arena_with_only_the_anthropic_key(router):
    assert router.chat_outside_models_by_name[OPUS].model == "claude-opus-5-5"


def test_opus_is_called_on_anthropics_own_api(router):
    backend = router.chat_outside_models_by_name[OPUS]
    assert backend.api_base == "https://api.anthropic.com/v1"


def test_opus_joins_no_general_pool(router):
    assert OPUS not in router.models_by_name
    assert not any(isinstance(m, AnthropicArena) for m in router.all_models_by_cost)


def test_opus_is_refused_to_chat_even_when_named(router):
    assert router.chat_outside_models([OPUS], fail_open=True) == []


def test_the_general_anthropic_models_are_unchanged(router):
    assert "anthropic/claude-opus-4-8" in router.models_by_name


def test_opus_is_not_registered_without_a_key():
    with patch.object(ml_models, "get_env_variable", return_value=None):
        router = MLRouter()
    assert OPUS not in router.chat_outside_models_by_name
