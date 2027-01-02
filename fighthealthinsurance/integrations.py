"""The outside services the site uses, and whether each is set up and working.

The staff Integrations page lists them (IntegrationsView), and the staff
dashboard shows how many need attention. Two kinds of evidence go in:

* configuration, read from this process each time: which settings are set;
* a live check, for the services that have one: the email server takes our
  login, USPSTF takes our key, CMS answers. The page runs them, and so does
  ``manage.py refresh_integrations`` daily
  (k8s/refresh-integrations-cronjob.yaml). Each result is kept in
  IntegrationCheck, so the dashboard shows the last one without calling
  anybody.

A service that is not set up properly reads MISSING: nothing set, only part
of it set, or credentials the other end refuses. Something set up that
doesn't work for another reason (a timeout, a server that is down) reads
FAILING. An optional service with nothing set is OFF, and is nobody's problem.

Only the names of settings are ever shown, never their values, and a check's
detail is our own text with at most an error class or a status code in it.
"""

import asyncio
import concurrent.futures
import datetime
import smtplib
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from django.conf import settings
from django.utils import timezone
from loguru import logger

from fighthealthinsurance.env_utils import get_env_variable, is_deployed_environment

OK = "ok"
# Set up, and there is no live check or it hasn't run yet.
SET = "set"
FAILING = "failing"
MISSING = "missing"
OFF = "off"
STATES = (OK, SET, FAILING, MISSING, OFF)
ATTENTION = (MISSING, FAILING)

EVIDENCE = "Medical evidence and coverage rules"
COMMUNICATION = "Email and fax"
SITE = "Payments, forms and monitoring"
REVIEW = "Model checks and reviewers"

# How long one live check may take, and how long the page waits for them all.
CHECK_TIMEOUT_S = 12.0
ALL_CHECKS_TIMEOUT_S = 20.0
# USPSTF asks that its data be refreshed about once a week.
USPSTF_SYNC_EVERY = datetime.timedelta(days=6)
USPSTF_STALE_AFTER = datetime.timedelta(days=21)

USPSTF = "uspstf"
CMS = "cms_coverage"
EMAIL = "email"


@dataclass(frozen=True)
class CheckResult:
    state: str
    detail: str = ""
    # Figures worth keeping, such as CMS's policy counts.
    data: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Need:
    """One thing a service needs: any of ``names`` set, as a Django setting
    or an environment variable. ``shown`` is what to call it on the page when
    the setting's name isn't the variable's."""

    names: Tuple[str, ...]
    shown: str = ""

    @property
    def label(self) -> str:
        return self.shown or " or ".join(self.names)

    def met(self) -> bool:
        for name in self.names:
            value = getattr(settings, name, None) or get_env_variable(name)
            if str(value or "").strip():
                return True
        return False


def _need(*names: str, shown: str = "") -> Need:
    return Need(names, shown)


@dataclass(frozen=True)
class Integration:
    key: str
    label: str
    description: str
    group: str
    needs: Tuple[Need, ...] = ()
    # Nothing set is a choice, not a fault. Part of it set is still MISSING.
    optional: bool = False
    # Calls the service. Runs on a worker thread, so it must not use the
    # database. Only run when every need is met.
    live_check: Optional[Callable[[], CheckResult]] = None
    # A further look at this server's own set-up: no network.
    local_check: Optional[Callable[[], Optional[CheckResult]]] = None


def _check_uspstf() -> CheckResult:
    from fighthealthinsurance.uspstf_api import (
        USPSTFClient,
        USPSTFError,
        USPSTFKeyError,
    )

    try:
        # One search, not the whole data set: enough to see the key taken.
        asyncio.run(
            USPSTFClient(timeout=CHECK_TIMEOUT_S).fetch(
                {"age": "50", "sex": "Female", "grade": "A"}
            )
        )
    except USPSTFKeyError as e:
        return CheckResult(MISSING, str(e))
    except USPSTFError as e:
        return CheckResult(FAILING, str(e))
    return CheckResult(OK, "The API accepted our key.")


def _uspstf_cache() -> Optional[CheckResult]:
    """A key that works is no use until a sync has run with it."""
    from fighthealthinsurance.uspstf_api import cache_status

    status = cache_status()
    if not status.live:
        return CheckResult(
            FAILING,
            "Recommendations have not been synced yet, so the short bundled "
            "list is in use. Run manage.py sync_uspstf.",
        )
    if (
        status.last_synced is None
        or timezone.now() - status.last_synced > USPSTF_STALE_AFTER
    ):
        return CheckResult(
            FAILING,
            (
                f"Recommendations were last synced "
                f"{status.last_synced:%Y-%m-%d}. Run manage.py sync_uspstf."
                if status.last_synced
                else "Recommendations have no sync date. Run manage.py sync_uspstf."
            ),
        )
    return None


def _check_cms() -> CheckResult:
    from fighthealthinsurance.cms_coverage_api import count_coverage_policies

    counts = asyncio.run(count_coverage_policies(timeout=CHECK_TIMEOUT_S))
    if counts is None:
        return CheckResult(FAILING, "CMS did not return its full policy lists.")
    ncds, lcds = counts
    if not ncds or not lcds:
        return CheckResult(FAILING, "CMS returned an empty policy list.")
    return CheckResult(
        OK, f"{ncds} NCDs and {lcds} LCDs in force.", {"ncds": ncds, "lcds": lcds}
    )


def _sends_by_smtp() -> bool:
    return str(settings.EMAIL_BACKEND).endswith("smtp.EmailBackend")


def _email_backend() -> Optional[CheckResult]:
    if _sends_by_smtp():
        return None
    return CheckResult(OFF, "This server doesn't send email by SMTP (EMAIL_BACKEND).")


def _check_email() -> CheckResult:
    """Connect, start TLS and log in as sending does, and send nothing."""
    from django.core.mail import get_connection

    connection: Any = get_connection(fail_silently=False, timeout=CHECK_TIMEOUT_S)
    try:
        connection.open()
    except smtplib.SMTPAuthenticationError as e:
        return CheckResult(
            MISSING, f"The email server refused our login (code {e.smtp_code})."
        )
    except smtplib.SMTPNotSupportedError:
        return CheckResult(
            MISSING, "The email server doesn't offer the TLS or login we're set to use."
        )
    except Exception as e:
        return CheckResult(
            FAILING, f"Could not connect to the email server ({type(e).__name__})."
        )
    finally:
        try:
            connection.close()
        except Exception as e:
            logger.debug(f"Closing the email check's connection: {type(e).__name__}")
    return CheckResult(OK, "Logged in to the email server.")


def _geoip_file() -> Optional[CheckResult]:
    from fhi_users.audit import geo_lookup_status

    enabled, _reason = geo_lookup_status()
    if enabled:
        return None
    return CheckResult(MISSING, "The database file is missing or can't be used.")


INTEGRATIONS: Tuple[Integration, ...] = (
    Integration(
        USPSTF,
        "USPSTF preventive services",
        "Graded preventive-care recommendations for appeals, chat and denial "
        "classification. Without the key, a short bundled list is used.",
        EVIDENCE,
        needs=(_need("USPSTF_API_KEY"),),
        live_check=_check_uspstf,
        local_check=_uspstf_cache,
    ),
    Integration(
        CMS,
        "CMS Medicare Coverage Database",
        "National and local coverage determinations (NCDs and LCDs) cited in "
        "appeals. Needs no key.",
        EVIDENCE,
        live_check=_check_cms,
    ),
    Integration(
        "nice",
        "NICE syndication",
        "UK clinical guidance as international evidence in appeals.",
        EVIDENCE,
        needs=(_need("NICE_API_KEY"),),
        optional=True,
    ),
    Integration(
        "ncbi",
        "NCBI / PubMed key",
        "Raises PubMed's rate limit. PubMed search works without it.",
        EVIDENCE,
        needs=(_need("NCBI_API_KEY"),),
        optional=True,
    ),
    Integration(
        "serpent",
        "Serpent web search",
        "Web search for extra, relevance-judged appeal citations.",
        EVIDENCE,
        needs=(_need("APISERPANT_KEY", "SERPENT_API_KEY"),),
        optional=True,
    ),
    Integration(
        EMAIL,
        "Email server",
        "Every email the site sends: appeals, follow-ups, sign-ins.",
        COMMUNICATION,
        needs=(
            _need("EMAIL_HOST"),
            _need("EMAIL_HOST_USER"),
            _need("EMAIL_HOST_PASSWORD"),
        ),
        live_check=_check_email,
    ),
    Integration(
        "sonic",
        "Sonic fax",
        "Sends appeals by fax. Its live login is on the System Status page.",
        COMMUNICATION,
        needs=(
            _need("SONIC_USERNAME"),
            _need("SONIC_PASSWORD"),
            _need("SONIC_TOKEN"),
        ),
    ),
    Integration(
        "stripe",
        "Stripe",
        "Payments and donations.",
        SITE,
        needs=(
            _need("STRIPE_API_SECRET_KEY", shown="STRIPE_LIVE_SECRET_KEY"),
            _need("STRIPE_API_PUBLISHABLE_KEY", shown="STRIPE_LIVE_PUBLISHABLE_KEY"),
            _need("STRIPE_WEBHOOK_SECRET"),
        ),
    ),
    Integration(
        "recaptcha",
        "reCAPTCHA",
        "Keeps bots out of the public forms.",
        SITE,
        needs=(_need("RECAPTCHA_PUBLIC_KEY"), _need("RECAPTCHA_PRIVATE_KEY")),
    ),
    Integration(
        "sentry",
        "Sentry",
        "Error reports.",
        SITE,
        needs=(_need("SENTRY_ENDPOINT"),),
    ),
    Integration(
        "geoip",
        "GeoIP database",
        "Guesses a visitor's state for chat, and their network.",
        SITE,
        needs=(_need("FHI_GEOIP_CITY_DB"),),
        local_check=_geoip_file,
    ),
    Integration(
        "log_analytics",
        "Azure Log Analytics",
        "Ships app logs to a workspace.",
        SITE,
        needs=(
            _need("LOG_ANALYTICS_WORKSPACE_ID"),
            _need("LOG_ANALYTICS_WORKSPACE_KEY"),
        ),
        optional=True,
    ),
    Integration(
        "typesafe",
        "TypeSafe (Jev)",
        "Scores letters, triages denials and judges research. Its use and "
        "last outcomes are on the System Status page.",
        REVIEW,
        needs=(_need("TYPESAFE_API_KEY"),),
        optional=True,
    ),
    Integration(
        "humanjudge",
        "HumanJudge",
        "Outside human review of Appeal Arena drafts.",
        REVIEW,
        needs=(_need("HUMANJUDGE_API_KEY"),),
        optional=True,
    ),
    Integration(
        "rentahuman",
        "RentAHuman",
        "Paid reviewers in the Appeal Arena.",
        REVIEW,
        needs=(_need("RENTAHUMAN_API_KEY"), _need("RENTAHUMAN_WEBHOOK_SECRET")),
        optional=True,
    ),
)


def _unset(integration: Integration) -> List[str]:
    return [need.label for need in integration.needs if not need.met()]


def _configuration(integration: Integration) -> Optional[CheckResult]:
    """What the settings alone settle: MISSING or OFF, or None when
    everything the service needs is set."""
    if integration.key == EMAIL:
        # A server that writes its mail to files needs no login.
        backend = _email_backend()
        if backend is not None:
            return backend
    unset = _unset(integration)
    if not unset:
        return None
    if integration.optional and len(unset) == len(integration.needs):
        return CheckResult(OFF)
    return CheckResult(MISSING, f"Not set: {', '.join(unset)}.")


def _locally(integration: Integration) -> Optional[CheckResult]:
    if integration.local_check is None:
        return None
    try:
        return integration.local_check()
    except Exception as e:
        logger.opt(exception=True).warning(
            f"Integration {integration.key}: local check failed"
        )
        return CheckResult(FAILING, f"Could not check ({type(e).__name__}).")


def run_live_checks() -> None:
    """Call every service that has a live check and everything it needs, all
    at once, and keep each result. Never raises for a service's failure."""
    from fighthealthinsurance.models import IntegrationCheck

    pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=4, thread_name_prefix="integration-check"
    )
    try:
        futures = {
            pool.submit(i.live_check): i
            for i in INTEGRATIONS
            if i.live_check is not None and _configuration(i) is None
        }
        concurrent.futures.wait(futures, timeout=ALL_CHECKS_TIMEOUT_S)
        for future, integration in futures.items():
            if not future.done():
                result = CheckResult(FAILING, "No answer in time.")
            else:
                try:
                    result = future.result()
                except Exception as e:
                    logger.warning(
                        f"Integration {integration.key}: check raised "
                        f"{type(e).__name__}"
                    )
                    result = CheckResult(
                        FAILING, f"The check failed ({type(e).__name__})."
                    )
            now = timezone.now()
            values: Dict[str, Any] = {
                "state": result.state,
                "detail": result.detail[:300],
                "checked_at": now,
            }
            if result.data:
                # A failed check leaves the last figures, with their date.
                values["data"] = dict(result.data)
                values["data_at"] = now
            IntegrationCheck.objects.update_or_create(
                key=integration.key, defaults=values
            )
    finally:
        # A stuck call must not hold the page: leave its thread to finish.
        pool.shutdown(wait=False, cancel_futures=True)


def integration_states() -> List[Dict[str, Any]]:
    """One row per integration, in INTEGRATIONS order: its state, why, and
    when it was last checked live. Reads settings and the database only."""
    from fighthealthinsurance.models import IntegrationCheck

    checks = {check.key: check for check in IntegrationCheck.objects.all()}
    rows = []
    for integration in INTEGRATIONS:
        check = checks.get(integration.key) if integration.live_check else None
        checked_at = None
        result = _configuration(integration)
        if result is None:
            # Set up, as far as the settings say. The service's own refusal
            # comes before what we found here.
            if check is not None:
                checked_at = check.checked_at
                result = CheckResult(check.state, check.detail)
            if result is None or result.state == OK:
                result = _locally(integration) or result
        if result is None:
            result = CheckResult(
                SET, "Not checked yet." if integration.live_check else ""
            )
        rows.append(
            {
                "integration": integration,
                "state": result.state,
                "detail": result.detail,
                "needs": [need.label for need in integration.needs],
                "checked_at": checked_at,
            }
        )
    return rows


def grouped(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rows by group, groups in the order they first appear."""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row["integration"].group, []).append(row)
    return [{"name": name, "rows": members} for name, members in groups.items()]


def summary(rows: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    """How many rows are in each state, every state present."""
    counts = {state: 0 for state in STATES}
    for row in rows:
        counts[row["state"]] += 1
    return counts


def needing_attention(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [row for row in rows if row["state"] in ATTENTION]


def coverage_policy_counts() -> Dict[str, Any]:
    """The NCD and LCD counts of the last check that got them, and when;
    None for each before the first."""
    from fighthealthinsurance.models import IntegrationCheck

    check = IntegrationCheck.objects.filter(key=CMS).first()
    data = check.data if check is not None else {}
    return {
        "ncds": data.get("ncds"),
        "lcds": data.get("lcds"),
        "counted_at": check.data_at if check is not None else None,
    }


_startup_warning_emitted = False


def warn_if_integrations_missing() -> None:
    """At startup, one warning that names each integration whose settings are
    missing, and the settings. Only in a real deployment, where they are
    meant to be there. Settings only: no database, no network."""
    global _startup_warning_emitted
    if _startup_warning_emitted or not is_deployed_environment():
        return
    _startup_warning_emitted = True
    missing = []
    for integration in INTEGRATIONS:
        result = _configuration(integration)
        if result is not None and result.state == MISSING:
            missing.append(f"{integration.label} ({', '.join(_unset(integration))})")
    if missing:
        logger.warning(
            f"Integrations not set up: {'; '.join(missing)}. See "
            f"/timbit/help/integrations."
        )
