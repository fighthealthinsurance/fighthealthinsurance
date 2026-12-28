"""The header, after nine links became seven.

The nav asked a person in the middle of a denial to choose between Chat,
Explain Denial, Understand Policy, About Our AI, How to Help, Resources/Blogs,
Remove Your Data, Professional and Generate Appeal. On a phone that is the
whole first screen before any of the page.

It is seven now: About, Explain Denial/Policy (a dropdown holding the two
Explain pages), Resources (Guides and Blog), Delete, Help (the Join the Fight
page, which used to sit under Resources as "How to help"), Professional, and
Generate Appeal as the one highlighted thing. Chat became a button in the
corner on every page. About Our AI moved to the footer, which is why one of
these tests checks the footer rather than the header: removing it from the nav
without putting it anywhere would have lost the page.

The dropdowns are <details>, so nothing here needs JavaScript to open.
"""

import re

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse


def _static(*parts):
    from pathlib import Path

    from django.conf import settings

    return Path(settings.BASE_DIR, "fighthealthinsurance", "static", *parts)


def _nav(html: str) -> str:
    """Just the header, so a footer link cannot satisfy a nav assertion."""
    start = html.index('<details class="fhi-nav"')
    return html[start : html.index("</section>", start)]


class TheNavIsSevenThingsTest(TestCase):
    def setUp(self):
        self.html = self.client.get(reverse("root")).content.decode()

    def test_the_seven_are_there_in_order(self):
        nav = _nav(self.html)
        wanted = [
            "About",
            "Explain Denial/Policy",
            "Resources",
            "Delete",
            "Help",
            "Professional",
            "Generate Appeal",
        ]
        found = [w for w in wanted if w in nav]
        self.assertEqual(found, wanted, "a nav item is missing")
        self.assertIn(reverse("about"), nav, "About does not go to the about page")

        positions = [nav.index(w) for w in wanted]
        self.assertEqual(
            positions, sorted(positions), "the nav is not in the agreed order"
        )

    def test_chat_and_about_our_ai_left_the_nav(self):
        nav = _nav(self.html)

        self.assertNotIn("Chat", nav, "Chat is still in the header")
        self.assertNotIn("About Our AI", nav)
        self.assertNotIn("How to help", nav, "How to help is the Help item now")
        self.assertNotIn(">Delete Data<", nav, "Delete Data is Delete now")

    def test_generate_appeal_is_the_last_and_the_highlighted_one(self):
        nav = _nav(self.html)

        self.assertIn("fhi-nav-cta", nav)
        self.assertGreater(
            nav.index("Generate Appeal"),
            nav.index("Professional"),
            "Generate Appeal should sit rightmost",
        )

    def test_generate_appeal_is_outside_the_menu_that_phones_close(self):
        nav = _nav(self.html)
        menu_end = nav.index("</ul>\n            </details>")

        self.assertGreater(
            nav.index("fhi-nav-cta"),
            menu_end,
            "a closed menu would hide Generate Appeal",
        )

    def test_each_dropdown_holds_what_it_was_given(self):
        nav = _nav(self.html)

        for label, route in (
            ("Explain Denial", "explain_denial"),
            ("Explain Policy", "understand_policy"),
            ("Guides", "other-resources"),
            ("Blog", "blog"),
        ):
            self.assertIn(label, nav)
            self.assertIn(reverse(route), nav)

    def test_help_is_its_own_item_and_goes_to_join_the_fight(self):
        nav = _nav(self.html)

        help_link = f'href="{reverse("how-to-help")}" class="fhi-nav-link">Help</a>'
        self.assertIn(help_link, nav)
        self.assertGreater(nav.index(">Help<"), nav.index(">Delete<"))
        self.assertLess(nav.index(">Help<"), nav.index("Professional"))


class NothingInTheHeaderNeedsJavaScriptTest(TestCase):
    """The reported defect: Resources "doesn't always work when you click it".

    Everything that opens in this header is a <details>, so it opens with the
    CDN blocked, with JavaScript off, and before any script has run.
    """

    def test_no_bootstrap_toggles_remain_in_the_header(self):
        html = self.client.get(reverse("root")).content.decode()
        nav = _nav(html)

        self.assertNotIn("data-bs-toggle", nav)
        self.assertNotIn("dropdown-toggle", nav)
        self.assertNotIn("navbar-collapse", nav)
        # Nor anywhere else: the body carried Bootstrap 3 scrollspy attributes
        # aimed at .navbar-collapse.
        self.assertNotIn("data-spy", html)

    def test_the_chat_button_keeps_its_name_and_stays_off_paper(self):
        """Below 575px the word is hidden and the icon is aria-hidden, which
        left an unnamed link; aria-label carries the name at every width.
        And a fixed control has no place in a printed privacy policy."""
        html = self.client.get("/").content.decode()
        self.assertIn(
            'class="fhi-chat-button" id="fhi-chat-button" aria-label="Chat"', html
        )
        css = _static("css", "custom.css").read_text()
        printed = css[css.index("@media print") :]
        self.assertIn(".fhi-chat-button", printed[: printed.index("}") + 1])

    def test_the_menu_is_open_in_the_markup_and_closed_on_phones_by_a_script(self):
        """A closed <details> renders nothing whatever CSS says, and desktop
        hides the toggle, so `open` has to be in the markup for a desktop
        to have a nav at all. The four lines that close it on phones are
        inline, not a library: blocked, the menu is open, not missing."""
        html = self.client.get("/").content.decode()
        self.assertIn('<details class="fhi-nav" id="navbar" open>', html)
        self.assertIn("menu.open = false", html)
        # The script, the desktop row and the no-script rule share a breakpoint.
        self.assertIn("window.matchMedia('(min-width: 1150px)')", html)
        self.assertIn(
            "@media (min-width: 1150px) {\n    /* Desktop: always open",
            _static("css", "custom.css").read_text(),
        )
        self.assertIn(
            "@media (scripting: none) and (width < 1150px)",
            _static("css", "main.css").read_text(),
        )
        # And the fallback for browsers that ignore name= on <details>:
        # one group opening closes the others by hand.
        self.assertIn("other.open = false", html)

    @override_settings(DENIAL_WATCH_PAGE_ENABLED=True)
    def test_the_menu_and_every_dropdown_are_details(self):
        html = self.client.get(reverse("root")).content.decode()
        nav = _nav(html)

        self.assertIn('<details class="fhi-nav"', html)
        self.assertEqual(
            nav.count('<details class="fhi-nav-group" name="fhi-nav-group">'),
            4,
            "Explain, Resources, Denial Watch and Professional should all be native "
            "disclosures sharing one name, so that opening one closes the others",
        )


class ChatAndAboutOurAiStillHaveDoorsTest(TestCase):
    def test_chat_is_a_button_on_every_page(self):
        for route in ("root", "scan", "about"):
            with self.subTest(page=route):
                html = self.client.get(reverse(route)).content.decode()

                self.assertIn("fhi-chat-button", html)
                self.assertIn(reverse("chat"), html)

    def test_about_our_ai_is_in_the_footer(self):
        html = self.client.get(reverse("root")).content.decode()
        footer = html[html.index("<footer") :]

        self.assertIn("About Our AI", footer)
        self.assertIn(reverse("about-ai"), footer)


class TheStyleIsOursTest(SimpleTestCase):
    def test_the_nav_and_chat_button_are_styled_from_the_tokens(self):
        from pathlib import Path

        from django.conf import settings

        css = (
            Path(settings.BASE_DIR)
            / "fighthealthinsurance"
            / "static"
            / "css"
            / "custom.css"
        ).read_text()

        for selector in (".fhi-nav-list", ".fhi-nav-cta a", ".fhi-chat-button"):
            self.assertIn(selector, css, f"{selector} is not styled")

        # Tap targets, the same 44px rule the rest of the nav follows.
        block = css[css.index("/* ---- The header") :]
        self.assertGreaterEqual(
            len(re.findall(r"min-height:\s*44px", block)),
            3,
            "the nav rows and the chat button need a 44px minimum",
        )
        # The Menu toggle is taller still: it fills the logo's line.
        self.assertIn("--fhi-nav-row: 75px", block)
        self.assertRegex(
            block, r"\.fhi-nav-toggle \{[^}]*min-height: var\(--fhi-nav-row\)"
        )
