"""The "Generating your appeals" panel stays out of the way on a phone.

The panel used to be styled inline by appeal_fetcher.ts as a fixed box 80px
from the top of the window. On a phone that put it under the sticky header,
over almost half the screen, for the whole one to three minute wait. Its
look now lives in custom.css, where a phone keeps it in the page.
"""

import pytest

from tests.parallel.test_contrast import (
    REPO_ROOT,
    contrast_ratio,
    custom_properties,
    load_rules,
    parse_colour,
    resolve_vars,
)

FETCHER = REPO_ROOT / "fighthealthinsurance" / "static" / "js" / "appeal_fetcher.ts"
PANEL = "#appeal-status-indicator"


def _declarations(selector: str, media_has: str = "") -> dict[str, str]:
    found: dict[str, str] = {}
    for rule in load_rules():
        if rule.stylesheet != "custom.css" or rule.selector != selector:
            continue
        if media_has and media_has not in rule.media.replace(" ", ""):
            continue
        if not media_has and rule.media:
            continue
        for prop, value, _ in rule.declarations:
            found[prop] = value
    return found


def test_the_fetcher_no_longer_positions_the_panel_inline() -> None:
    source = FETCHER.read_text()
    assert "position: fixed" not in source
    assert "statusDiv.style.cssText" not in source


def test_the_panel_floats_beside_the_page_on_a_wide_screen() -> None:
    assert _declarations(PANEL).get("position") == "fixed"


def test_the_panel_stays_in_the_page_on_a_phone() -> None:
    phone = _declarations(PANEL, "max-width:768px")
    assert (
        phone.get("position"),
        phone.get("min-width"),
        phone.get("max-width"),
    ) == ("static", "0", "none")


def test_the_panel_background_is_white() -> None:
    """The ground every colour below is measured against."""
    assert _declarations(PANEL).get("background") == "#fff"


@pytest.mark.parametrize(
    "selector",
    [
        ".appeal-status-title",
        "#status-count",
        "#appeal-wait-times",
        "#appeal-wait-times .appeal-wait-value",
        "#status-message",
    ],
)
def test_the_panel_text_is_readable_on_the_panel(selector: str) -> None:
    """Small text needs 4.5:1. The drafts count, #7B920A at 13.6px, was 3.52:1."""
    variables = custom_properties(load_rules())
    colour = parse_colour(resolve_vars(_declarations(selector)["color"], variables))
    assert colour is not None
    assert contrast_ratio(colour[:3], (255, 255, 255)) >= 4.5
