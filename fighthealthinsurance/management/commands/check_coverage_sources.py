"""Recheck the sources behind the coverage tables, and report what to reread.

The coverage rules (``service_coverage``), the state Medicaid policies
(``medicaid_state_policies``) and the state laws for insured plans
(``state_service_laws``) are written by hand from public sources that change
during the year. This changes nothing. It reports::

    python manage.py check_coverage_sources
    python manage.py check_coverage_sources --state NC --topic weight_loss_drugs
    python manage.py check_coverage_sources --offline

* DATES: entries that start or stop applying soon, or have stopped, and state
  entries nobody has read for a long time. ``--offline`` stops here.
* CHANGED: a state page that no longer has the words an entry was written from,
  or a federal regulation amended since ``RULES_CHECKED``.
* COULD NOT READ: open these by hand. Many state sites refuse scripts, so this
  does not mean that the policy changed.

Exits with an error when anything is CHANGED, so a scheduled run can tell.
docs/updating-coverage-policies.md says what to do with each.
"""

import datetime
import html
import io
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterator, NamedTuple, Optional

from django.core.management.base import BaseCommand, CommandError

import requests

from fighthealthinsurance.medicaid_state_policies import STATE_MEDICAID_POLICIES
from fighthealthinsurance.pdf_text import read_mupdf_pages
from fighthealthinsurance.service_coverage import (
    _MEDICAID_GENERAL,
    RULES_CHECKED,
    SERVICE_CASES,
    CoverageRule,
)
from fighthealthinsurance.state_policies import StatePolicy
from fighthealthinsurance.state_service_laws import STATE_SERVICE_LAWS

_TIMEOUT = 40
_WORKERS = 8
_SOON = datetime.timedelta(days=60)
_MAX_PAGES = 3000
_MAX_CHARS = 20_000_000
_ECFR_SECTION = re.compile(r"ecfr\.gov/current/title-(\d+)/section-([\w.-]+)$")
_ECFR_VERSIONS = "https://www.ecfr.gov/api/versioner/v1/versions/title-{}.json"
# A page with less text than this is an error page or one that needs a browser.
_MIN_PAGE = 300
# So is one that asks whether we are a person, whatever its length.
_BLOCKED = re.compile(r"captcha|you are a bot|access denied|just a moment", re.I)


class Entry(NamedTuple):
    label: str
    policy: StatePolicy


def state_entries(state: Optional[str], topic: Optional[str]) -> Iterator[Entry]:
    for kind, table in (
        ("Medicaid", STATE_MEDICAID_POLICIES),
        ("law", STATE_SERVICE_LAWS),
    ):
        for abbr, topics in table.items():
            for name, policies in topics.items():
                if state in (None, abbr) and topic in (None, name):
                    for policy in policies:
                        yield Entry(f"{abbr} {kind} {name}: {policy.source}", policy)


def federal_rules() -> list[CoverageRule]:
    rules = {
        rule.name: rule
        for case in SERVICE_CASES
        for rule in case.private + case.medicare + case.medicaid
    }
    rules.update({rule.name: rule for rule in _MEDICAID_GENERAL})
    return list(rules.values())


def _plain(text: str) -> str:
    """Letters and digits alone, since pages differ in spacing and quote marks."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def page_text(content: bytes) -> str:
    """The text of a fetched web page, PDF or Word file."""
    if content[:4] == b"%PDF":
        pages = read_mupdf_pages(content, _MAX_PAGES, _MAX_CHARS, timeout_secs=120)
        return " ".join(page["text"] for page in pages)
    if content[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(content)) as word:
            content = word.read("word/document.xml")
    text = content.decode("utf-8", "ignore")
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", text)
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def has_quote(text: str, quote: str) -> bool:
    """Whether the page still has the quote, whole or sentence by sentence (a
    quote may join passages, and a page may number its clauses)."""
    # Bills number their lines, in the middle of a sentence.
    unnumbered = re.sub(r"(?m)^\s*\d{1,4}\s+", "", text)
    whole = _plain(quote)
    parts = [_plain(p) for p in re.split(r"\.\.\.|…|[.;:]", quote)]
    parts = [p for p in parts if len(p) > 25]
    for page in (_plain(text), _plain(unnumbered)):
        if whole in page or (parts and all(p in page for p in parts)):
            return True
    return False


def _fetch(url: str) -> Optional[str]:
    """The page's text, or None when it could not be read."""
    try:
        response = requests.get(
            url, timeout=_TIMEOUT, headers={"User-Agent": "Mozilla/5.0"}
        )
        response.raise_for_status()
        text = page_text(response.content)
    except Exception:
        return None
    if len(_plain(text)) < _MIN_PAGE or _BLOCKED.search(text[:3000]):
        return None
    return text


def _last_amended(title: str, section: str) -> Optional[datetime.date]:
    """When eCFR says a section last changed, or None when it does not say."""
    try:
        response = requests.get(
            _ECFR_VERSIONS.format(title),
            params={"section": section},
            timeout=_TIMEOUT,
        )
        response.raise_for_status()
        return max(
            datetime.date.fromisoformat(version["date"])
            for version in response.json()["content_versions"]
        )
    except Exception:
        return None


class Command(BaseCommand):
    help = "Report coverage rules and state policies whose sources need rereading."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--state", type=str.upper, help="One state's code.")
        parser.add_argument("--topic", help="One topic, such as weight_loss_drugs.")
        parser.add_argument(
            "--offline", action="store_true", help="Check dates only; fetch nothing."
        )
        parser.add_argument(
            "--max-age",
            type=int,
            default=180,
            help="Days before a state entry is due to be read again (default 180).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        entries = list(state_entries(options["state"], options["topic"]))
        whole = not (options["state"] or options["topic"])
        if not entries and not whole:
            raise CommandError("No state entry has that state and topic.")
        rules = federal_rules() if whole else []
        self._report("DATES", self._dates(entries, rules, options["max_age"]))
        if options["offline"]:
            return
        changed, unread = self._fetch_all(entries, rules)
        self._report("CHANGED", changed)
        self._report("COULD NOT READ", unread)
        if changed:
            raise CommandError(f"{len(changed)} sources changed.")

    def _report(self, title: str, lines: list[str]) -> None:
        self.stdout.write(f"{title}: {len(lines)}")
        for line in lines:
            self.stdout.write(f"  {line}")

    def _dates(
        self, entries: list[Entry], rules: list[CoverageRule], max_age: int
    ) -> list[str]:
        today = datetime.date.today()
        lines = []
        dated: list[tuple[str, Any]] = [(e.label, e.policy) for e in entries]
        for label, item in dated + [(r.name, r) for r in rules]:
            if item.starts and today < item.starts:
                lines.append(f"starts {item.starts}: {label}")
            if item.ends and item.ends < today:
                lines.append(f"ended {item.ends}, remove or replace: {label}")
            elif item.ends and item.ends - today <= _SOON:
                lines.append(f"ends {item.ends}: {label}")
        old = datetime.timedelta(days=max_age)
        lines += [
            f"last read {e.policy.checked}: {e.label}"
            for e in entries
            if today - e.policy.checked > old
        ]
        if rules and today - RULES_CHECKED > old:
            lines.append(f"last read {RULES_CHECKED}: every federal rule")
        return sorted(lines)

    def _fetch_all(
        self, entries: list[Entry], rules: list[CoverageRule]
    ) -> tuple[list[str], list[str]]:
        changed, unread = [], []
        urls = sorted({e.policy.url for e in entries})
        sections = sorted(
            {
                match.groups()
                for rule in rules
                for source in rule.sources
                if (match := _ECFR_SECTION.search(source))
            }
        )
        with ThreadPoolExecutor(_WORKERS) as pool:
            amended = pool.map(lambda s: _last_amended(*s), sections)
            pages = dict(zip(urls, pool.map(_fetch, urls)))
        for (title, section), when in zip(sections, amended):
            name = f"{title} C.F.R. § {section}"
            if when is None:
                unread.append(f"{name} (eCFR)")
            elif when > RULES_CHECKED:
                changed.append(f"{name} amended {when}")
        for entry in entries:
            text = pages[entry.policy.url]
            if text is None:
                unread.append(f"{entry.label} {entry.policy.url}")
            elif not has_quote(text, entry.policy.quote):
                changed.append(f"{entry.label} {entry.policy.url}")
        return changed, unread
