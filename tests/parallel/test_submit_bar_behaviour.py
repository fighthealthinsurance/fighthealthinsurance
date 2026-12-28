"""The intake page's Submit follows the window only once it has been seen.

Before that it could be pressed without the optional choices, one of which is
ticked by default, ever having been on screen. Runs the real submit_bar.ts in
node over the shared fake page.
"""

import json
import subprocess

import pytest
from django.test import TestCase
from django.urls import reverse

from tests.parallel.test_entity_fetcher_behaviour import NODE, needs_node
from tests.parallel.test_scrub_whole_words_behaviour import (
    JS,
    REPO_ROOT,
    compile_typescript,
)

SCRIPT = """
const {buildPage, install} = require('./tests/js/fake_page.cjs');
const [module_, errors] = process.argv.slice(1);
const page = buildPage((errors === 'yes' ? '<div class="fhi-form-errors"></div>' : '') +
  '<div id="submit_bar"><button id="submit">Submit</button></div>');
install(page);
let look = () => {};
global.IntersectionObserver = function (heard) {
  look = heard;
  this.observe = () => {};
  this.disconnect = () => {};
};
require(module_).setupSubmitBar();
const follows = () =>
  page.document.getElementById('submit_bar').classList.contains('fhi-submit-bar-follows');
const seen = [follows()];
for (const isIntersecting of [false, true, false]) {
  look([{isIntersecting}]);
  seen.push(follows());
}
process.stdout.write(JSON.stringify(seen));
"""


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    out = tmp_path_factory.mktemp("submit-bar")
    compile_typescript(out, [JS / "submit_bar.ts"], cwd=JS)
    return out / "submit_bar.js"


def follows(compiled, errors: str) -> list[bool]:
    result = subprocess.run(
        [NODE, "-e", SCRIPT, str(compiled), errors],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@needs_node
def test_it_follows_only_after_it_has_been_on_screen(compiled):
    assert follows(compiled, "no") == [False, False, True, True]


@needs_node
def test_it_follows_at_once_on_a_page_the_server_sent_back(compiled):
    assert follows(compiled, "yes")[0] is True


class TheScanPageTest(TestCase):
    def test_the_bar_starts_as_an_ordinary_button(self):
        page = self.client.get(reverse("scan"))
        self.assertContains(page, '<div class="fhi-submit-bar" id="submit_bar">')
        self.assertNotContains(page, "fhi-submit-bar-follows")
