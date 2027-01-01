"""The state index's letters all show on a phone.

On a phone every .fhi-button-bar becomes one row that scrolls sideways. On
/state-help/ that row was the alphabet: 916px of letter buttons in a 334px
screen, with most of them out of sight and nothing saying they were there.
The letters wrap onto more rows instead.
"""

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from seleniumbase import BaseCase

from .fhi_selenium_base import FHISeleniumBase

BaseCase.main(__name__, __file__)

SMALL_PHONE = (334, 740)


class SeleniumTestStateIndexLetters(FHISeleniumBase, StaticLiveServerTestCase):
    fixtures = ["fighthealthinsurance/fixtures/initial.yaml"]

    @classmethod
    def setUpClass(cls):
        super(StaticLiveServerTestCase, cls).setUpClass()
        super(BaseCase, cls).setUpClass()

    @classmethod
    def tearDownClass(cls):
        super(StaticLiveServerTestCase, cls).tearDownClass()
        super(BaseCase, cls).tearDownClass()

    def test_every_letter_fits_without_scrolling_sideways(self):
        self.set_window_size(*SMALL_PHONE)
        self.open(f"{self.live_server_url}/state-help/")
        self.wait_for_ready_state_complete()
        widths = self.execute_script("""
            const bar = document.querySelector('.quick-jump .fhi-button-bar');
            if (!bar) { return 'NO BAR'; }
            return {scroll: bar.scrollWidth, client: bar.clientWidth,
                    letters: bar.querySelectorAll('a').length};
            """)
        assert widths != "NO BAR", "no letter bar on /state-help/"
        assert widths["letters"] >= 10, widths
        assert widths["scroll"] <= widths["client"], widths
