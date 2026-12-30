"""
Simple audit logging for security and analytics.

This module provides a straightforward audit logging system that tracks:
- API access patterns
- Unhandled API exceptions

It also holds the request tracking helpers (user agent, network and a
coarse US state guess) used by the denial, chat and payment flows.

Design goals:
- Simple: One model, minimal dependencies
- Privacy-aware: Professionals get full logs, consumers get minimal logs
- Optional: Controlled by ENABLE_AUDIT_LOGGING setting
"""

import ipaddress
import os
import threading
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Union, Protocol, Any
import typing

from django.conf import settings
from django.db import models
from django.http import HttpRequest

from django.contrib.auth.models import AnonymousUser
from loguru import logger

from fighthealthinsurance import client_network

if typing.TYPE_CHECKING:
    from rest_framework.request import Request as DRFRequest


class HasTrackingFields(Protocol):
    """Protocol for objects that have tracking fields."""

    user_agent: str
    asn: str
    asn_name: str
    ip_address: Optional[str]


class EventType(str, Enum):
    """Types of events we track."""

    # Authentication
    LOGIN_SUCCESS = "login_success"
    LOGIN_FAILED = "login_failed"
    LOGOUT = "logout"
    PASSWORD_CHANGED = "password_changed"

    # Account
    ACCOUNT_CREATED = "account_created"

    # API access
    API_ACCESS = "api_access"

    # Security
    PERMISSION_DENIED = "permission_denied"
    SUSPICIOUS_ACTIVITY = "suspicious_activity"
    EXCEPTION_ERROR = "exception_error"


class AuditLog(models.Model):
    """
    Simple audit log entry.

    Stores essential information about user actions for security and analytics.
    """

    id = models.BigAutoField(primary_key=True)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)

    # What happened
    event_type = models.CharField(max_length=50, db_index=True)
    description = models.TextField(blank=True, default="")

    # Who did it
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_logs",
    )
    # Stored for professionals only, like ip_address: a patient's username is
    # usually their email address, so other rows name the account by `user`.
    username = models.CharField(max_length=255, blank=True, default="")
    is_professional = models.BooleanField(default=False)

    # Where from (privacy-aware: only store for professionals)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True, default="")

    # Request context
    path = models.CharField(max_length=2048, blank=True, default="")
    method = models.CharField(max_length=10, blank=True, default="")
    status_code = models.PositiveSmallIntegerField(null=True, blank=True)
    response_time_ms = models.PositiveIntegerField(null=True, blank=True)

    # Extra data (JSON)
    extra_data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["user", "timestamp"]),
            models.Index(fields=["event_type", "timestamp"]),
        ]

    def __str__(self) -> str:
        if self.username:
            who = self.username
        elif self.user_id:
            who = f"user {self.user_id}"
        else:
            who = "anonymous"
        return f"{self.event_type} by {who} at {self.timestamp}"


def is_audit_enabled() -> bool:
    """Check if audit logging is enabled."""
    return getattr(settings, "ENABLE_AUDIT_LOGGING", False)


def get_client_ip(request: Union[HttpRequest, "DRFRequest"]) -> Optional[str]:
    """The address the client is connecting from.

    The one in CF-Connecting-IP when that holds an address. Cloudflare writes
    it on the requests it proxies; on any other request it is whatever the
    client sent. The forwarded address can be Cloudflare's own edge, so it is
    used only without a usable header (local dev, a request that didn't come
    through Cloudflare).
    """
    cf_ip = client_network.cf_ip_from_meta(request.META)
    if client_network.parse_ip(cf_ip) is not None:
        return cf_ip

    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        ip = str(x_forwarded_for).split(",")[0].strip()
        if ip:
            return ip

    x_real_ip = request.META.get("HTTP_X_REAL_IP")
    if x_real_ip:
        return str(x_real_ip).strip()

    remote_addr = request.META.get("REMOTE_ADDR")
    return str(remote_addr) if remote_addr else None


def get_client_ip_from_scope(scope: Optional[dict] = None) -> Optional[str]:
    """get_client_ip for a websocket scope."""
    if scope is None:
        return None

    cf_ip = client_network.cf_ip_from_scope(scope)
    if client_network.parse_ip(cf_ip) is not None:
        return cf_ip

    headers = typing.cast(dict[bytes, bytes], dict(scope.get("headers", [])))
    if b"x-forwarded-for" in headers:
        forwarded = headers[b"x-forwarded-for"].decode("utf-8", errors="ignore")
        return forwarded.split(",")[0].strip()
    if b"x-real-ip" in headers:
        return headers[b"x-real-ip"].decode("utf-8", errors="ignore").strip()

    client = scope.get("client")
    if isinstance(client, (list, tuple)) and client and client[0] is not None:
        return str(client[0])

    logger.warning("Unable to determine client IP from websocket scope")
    return None


# Client IPs can come from the unvalidated, client-controlled X-Forwarded-For
# header and are stored in CharField(max_length=64) columns (and Stripe metadata,
# which Stripe caps at 500 chars). Bound the value so a garbage/over-long header
# can't overflow the column or the metadata limit and fail the write.
CLIENT_IP_MAX_LENGTH = 64


def bound_client_ip(ip: Optional[str]) -> Optional[str]:
    """Truncate a header-derived IP to the stored column width, preserving None.

    The value is stored verbatim (never validated as a real IP) so spoofed/
    malformed input is retained for abuse investigation; only its length is
    bounded so the write can't fail.
    """
    if not ip:
        return None
    return ip[:CLIENT_IP_MAX_LENGTH]


def is_professional_user(user) -> bool:
    """Check if user is a professional (for determining data retention level)."""
    if not user or isinstance(user, AnonymousUser):
        return False

    # Cache the professional status on the user instance to avoid repeated queries.
    cached_value = getattr(user, "_is_professional_cached", None)
    if cached_value is not None:
        return bool(cached_value)

    try:
        from .models import ProfessionalUser

        # An account staff have deactivated is treated like any other user,
        # so its username and address are not kept either.
        is_professional = ProfessionalUser.objects.filter(
            user=user, active=True
        ).exists()
    except Exception:
        is_professional = False

    # Store the result on the user object for subsequent calls in this process/request.
    try:
        setattr(user, "_is_professional_cached", is_professional)
    except Exception:
        # If the user instance is immutable or doesn't allow attribute setting,
        # silently ignore caching and just return the computed value.
        pass

    return is_professional


def log_event(
    event_type: Union[EventType, str],
    request: Optional[Union[HttpRequest, "DRFRequest"]] = None,
    user=None,
    description: str = "",
    status_code: Optional[int] = None,
    response_time_ms: Optional[int] = None,
    extra_data: Optional[dict] = None,
) -> Optional[AuditLog]:
    """
    Log an audit event.

    Args:
        event_type: Type of event (use EventType enum)
        request: HTTP request object (optional)
        user: User object (optional, extracted from request if not provided)
        description: Human-readable description
        status_code: HTTP status code (for API events)
        response_time_ms: Response time in milliseconds
        extra_data: Additional JSON data to store

    Returns:
        Created AuditLog or None if logging is disabled
    """
    if not is_audit_enabled():
        return None

    try:
        # Get user from request if not provided
        if user is None and request is not None:
            user = getattr(request, "user", None)
            if isinstance(user, AnonymousUser):
                user = None

        # Determine if professional (affects what we store)
        is_pro = is_professional_user(user)

        # Build log entry
        log_entry = AuditLog(
            event_type=str(
                event_type.value if isinstance(event_type, EventType) else event_type
            ),
            description=description,
            user=user if user and not isinstance(user, AnonymousUser) else None,
            username=getattr(user, "username", "") if is_pro else "",
            is_professional=is_pro,
            extra_data=extra_data or {},
        )

        # Add request context
        if request is not None:
            log_entry.path = request.path[:2048] if request.path else ""
            log_entry.method = request.method or ""

            # Always store user_agent (not privacy-sensitive)
            log_entry.user_agent = request.META.get("HTTP_USER_AGENT", "")[:500]

            # Only store IP for professionals (privacy-sensitive)
            if is_pro:
                log_entry.ip_address = get_client_ip(request)

        if status_code is not None:
            log_entry.status_code = status_code
        if response_time_ms is not None:
            log_entry.response_time_ms = response_time_ms

        log_entry.save()
        return log_entry

    except Exception as e:
        logger.opt(exception=True).warning(f"Failed to create audit log: {e}")
        return None


# Convenience functions
def log_exception_error(
    request,
    error_type: str = "",
) -> Optional[AuditLog]:
    """Log an API exception event with request metadata for debugging.

    Stores the exception class, never its message or the query string, since
    either can carry personal details (Sentry records the full exception).
    The client address headers are kept for professionals only, the same rule
    log_event follows for ip_address.
    """
    extra_data = {"error_type": error_type[:200]}
    if request is not None and is_professional_user(getattr(request, "user", None)):
        x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR", "")
        extra_data["remote_addr"] = request.META.get("REMOTE_ADDR", "")[:100]
        extra_data["x_forwarded_for"] = str(x_forwarded_for)[:500]
        extra_data["x_real_ip"] = request.META.get("HTTP_X_REAL_IP", "")[:100]

    return log_event(
        EventType.EXCEPTION_ERROR,
        request=request,
        status_code=500,
        description=f"Unhandled exception: {error_type}"[:1000],
        extra_data=extra_data,
    )


def log_api_access(
    request,
    status_code: Optional[int] = None,
    response_time_ms: Optional[int] = None,
) -> Optional[AuditLog]:
    """Log API endpoint access."""
    return log_event(
        EventType.API_ACCESS,
        request=request,
        status_code=status_code,
        response_time_ms=response_time_ms,
    )


# Tracking utilities for denial/chat flows


def get_user_agent(request: Union[HttpRequest, "DRFRequest"]) -> str:
    """Extract user agent from request."""
    ua = request.META.get("HTTP_USER_AGENT", "")
    # Truncate to reasonable length
    return str(ua)[:500] if ua else ""


def _parse_ip_literal(ip_address: Optional[str]) -> Optional[str]:
    """Validate a client-supplied address before it reaches the geo parser.

    The callers can derive this from X-Forwarded-For / X-Real-IP, which are
    client-supplied and never validated upstream, so reject anything that is
    not a literal IP address and bound the work an arbitrary header value can
    cause. Returns the stripped literal, or None if it isn't one.
    """
    if not ip_address:
        return None
    candidate = str(ip_address).strip()
    if len(candidate) > 45:  # longest possible IPv6 form
        return None
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return None
    return candidate


def get_asn_info(ip_address: Optional[str]) -> tuple[str, str]:
    """
    Get ASN information for an IP address.

    Returns:
        Tuple of (asn_number, asn_name). Both empty strings if lookup fails.

    Uses the shared cached geoip2fast reader (see _get_geo_reader), which is
    only constructed when FHI_GEOIP_CITY_DB is set. Point it at an ASN-bearing
    database (geoip2fast-city-asn-ipv6.dat.gz) to get ASN data alongside the
    state guess; with the key unset this returns empty strings — the
    pre-geoip2fast behavior.
    """
    candidate = _parse_ip_literal(ip_address)
    if candidate is None:
        return ("", "")

    reader = _get_geo_reader()
    if reader is None:
        return ("", "")
    try:
        result = reader.lookup(candidate)
        if result is None:
            return ("", "")
        # geoip2fast (1.2.x) exposes asn_name and asn_cidr but NO numeric
        # ASN field, so the numeric slot stays empty with this library (as it
        # always has); the probe is kept for forks/builds that add one.
        asn_num = str(getattr(result, "asn", "") or "")
        asn_name = str(getattr(result, "asn_name", "") or "")[:200]
        return (asn_num, asn_name)
    except Exception:
        # Any lookup failure, return empty
        return ("", "")


# --- IP -> US state guess (for chat context, transient only) ---

# code -> full state name and lowercased-name -> canonical name, used to
# normalize whatever the geo database returns into the full name the
# chat/Medicaid tooling expects. Derived (lazily, on first lookup) from the
# Medicaid tooling's canonical state map: this file used to carry a third
# hand-typed 51-entry copy, which could silently drift from the map the
# chat/Medicaid layer actually matches the hint against. The import happens
# inside the helper because medicaid_api pulls in pandas, which must not
# become an import-time dependency of this audit/middleware module.
_us_state_tables: Optional[tuple[dict, dict]] = None


def _get_us_state_tables() -> tuple[dict, dict]:
    global _us_state_tables
    if _us_state_tables is None:
        from fighthealthinsurance.medicaid_api import _ABBR_TO_NAME

        by_code = {code.upper(): name for code, name in _ABBR_TO_NAME.items()}
        by_lower_name = {name.lower(): name for name in by_code.values()}
        _us_state_tables = (by_code, by_lower_name)
    return _us_state_tables


# The configuration key that switches IP geo lookups on: path to a
# geoip2fast CITY-level database (state guessing needs subdivision data,
# which the package's bundled country/ASN databases do not carry). Use
# geoip2fast-city-asn-ipv6.dat.gz to also get ASN data for get_asn_info.
# See README "GeoIP" section. Without it, guess_us_state and get_asn_info
# soft-fail to None/empty — a startup warning names this key.
GEOIP_CITY_DB_ENV = "FHI_GEOIP_CITY_DB"

# Lazily-created, cached geo reader (loading the database per lookup would be
# far too slow for a per-message call: the city database takes seconds to
# load). _geo_reader_failed remembers a failed init so we don't retry the
# import/load on every chat message. The FIRST call still pays the load, so
# async callers must wrap lookups in a thread (the chat consumer does).
_geo_reader: Any = None
_geo_reader_failed = False
_geo_reader_lock = threading.Lock()


def _get_geo_reader() -> Any:
    global _geo_reader, _geo_reader_failed
    if _geo_reader is not None or _geo_reader_failed:
        return _geo_reader
    with _geo_reader_lock:
        if _geo_reader is not None or _geo_reader_failed:
            return _geo_reader
        # Deliberately gated on the env key rather than falling back to the
        # package's bundled country database: without city data the state
        # guess can never work, and silently loading a database that can't
        # serve the feature just hides the misconfiguration (the startup
        # check warns instead).
        db_path = os.environ.get(GEOIP_CITY_DB_ENV)
        if not db_path:
            _geo_reader_failed = True
            return None
        try:
            from geoip2fast import GeoIP2Fast

            _geo_reader = GeoIP2Fast(geoip2fast_data_file=db_path)
        except Exception:
            # Missing package or unreadable database file: geo features are
            # an optional enhancement and must never break request handling.
            logger.opt(exception=True).warning(
                f"Failed to load GeoIP database from {GEOIP_CITY_DB_ENV}="
                f"{db_path!r}; IP state guessing and ASN lookups disabled."
            )
            _geo_reader_failed = True
            _geo_reader = None
    return _geo_reader


def peek_network_info(ip_address: Optional[str]) -> tuple[str, str]:
    """``(asn_name, country_code)`` for an IP address, from the geo database
    only if it is already loaded; ``("", "")`` otherwise.

    Never loads the database and never takes its lock, so it is safe on the
    event loop (a lookup in the loaded database is a bisect). The LLM usage
    metrics use it: losing the ASN for the few seconds the startup warm-up
    takes costs less than stalling every socket on the worker for the load.
    """
    candidate = _parse_ip_literal(ip_address)
    reader = _geo_reader
    if candidate is None or reader is None:
        return ("", "")
    try:
        result = reader.lookup(candidate)
    except Exception:
        return ("", "")
    if result is None:
        return ("", "")
    asn_name = str(getattr(result, "asn_name", "") or "")[:200]
    country = str(getattr(result, "country_code", "") or "").strip().upper()
    if len(country) != 2 or not (country.isascii() and country.isalpha()):
        country = ""
    return (asn_name, country)


def _reset_geo_reader_cache_for_tests() -> None:
    """Test hook: clear the cached geo reader / failure flag."""
    global _geo_reader, _geo_reader_failed
    with _geo_reader_lock:
        _geo_reader = None
        _geo_reader_failed = False


def geo_lookup_status() -> tuple[bool, Optional[str]]:
    """Whether IP geo lookups (state guess + ASN) are available, and why not.

    Cheap enough for startup: it checks the key and the package import but
    does NOT load the database (that happens lazily on first lookup).

    Returns:
        (enabled, reason) — reason is None when enabled, otherwise a short
        human-readable explanation naming the fix.
    """
    db_path = os.environ.get(GEOIP_CITY_DB_ENV)
    if not db_path:
        return (
            False,
            f"{GEOIP_CITY_DB_ENV} is not set (path to a geoip2fast city-level "
            f"database, e.g. geoip2fast-city-asn-ipv6.dat.gz)",
        )
    try:
        import geoip2fast  # noqa: F401
    except ImportError:
        return (False, "the geoip2fast package is not installed")
    if not os.path.exists(db_path):
        return (False, f"{GEOIP_CITY_DB_ENV}={db_path!r} does not exist")
    # Cheap sanity only -- a full parse would load the multi-second database
    # in every management command's ready(). A corrupt-but-nonempty file is
    # still caught (and warned about) lazily by _get_geo_reader on first use.
    if not os.access(db_path, os.R_OK):
        return (False, f"{GEOIP_CITY_DB_ENV}={db_path!r} is not readable")
    try:
        if os.path.getsize(db_path) == 0:
            return (False, f"{GEOIP_CITY_DB_ENV}={db_path!r} is an empty file")
    except OSError as e:
        return (False, f"{GEOIP_CITY_DB_ENV}={db_path!r} is not accessible: {e}")
    return (True, None)


_geo_startup_warning_emitted = False


def warn_if_geo_lookups_disabled() -> None:
    """Log a one-line startup warning when geo lookups are disabled.

    Soft fail by design: the chat state guess and ASN tracking silently
    degrade without the database, and this warning is the only signal — so
    it names the exact key to set. Called from AppConfig.ready(); guarded so
    repeat ready() calls (tests, autoreload) warn once per process.
    """
    global _geo_startup_warning_emitted
    if _geo_startup_warning_emitted:
        return
    _geo_startup_warning_emitted = True
    enabled, reason = geo_lookup_status()
    if enabled:
        logger.info(
            f"GeoIP lookups enabled ({GEOIP_CITY_DB_ENV}="
            f"{os.environ.get(GEOIP_CITY_DB_ENV)!r})"
        )
        return
    logger.warning(
        f"GeoIP lookups disabled: {reason}. Chat IP-based state guessing "
        f"and ASN tracking will soft-fail (return nothing). See the README "
        f"'GeoIP' section for setup."
    )


def warm_geo_reader_in_background() -> None:
    """Load the GeoIP database off the request path, at startup.

    The city database takes seconds to parse and the load is serialized on a
    process-global lock. Left lazy, that cost landed on whichever request
    touched geo first -- and one of those call sites
    (extract_tracking_info_from_scope -> get_asn_info) is a plain synchronous
    call inside the async WebSocket consumer, so the parse ran ON the event
    loop and stalled every other socket on the worker.

    Daemon thread so it never delays or blocks process shutdown; failures are
    already logged (and latched) by _get_geo_reader.
    """
    enabled, _ = geo_lookup_status()
    if not enabled:
        return

    def _warm() -> None:
        try:
            _get_geo_reader()
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(f"GeoIP warm-up failed: {type(e).__name__}: {e}")

    threading.Thread(target=_warm, name="geoip-warmup", daemon=True).start()


def _normalize_state_guess(value: str) -> Optional[str]:
    """Map a raw subdivision value (code or name) to a full US state name."""
    cleaned = value.strip()
    if not cleaned:
        return None
    # Some databases prefix subdivision codes with the country ("US-CA").
    if "-" in cleaned:
        cleaned = cleaned.rsplit("-", 1)[-1].strip()
    by_code, by_lower_name = _get_us_state_tables()
    if len(cleaned) == 2:
        return by_code.get(cleaned.upper())
    return by_lower_name.get(cleaned.lower())


def guess_us_state(ip_address: Optional[str]) -> Optional[str]:
    """Best-effort guess of the US state for an IP address, or None.

    Used to seed the chat with an UNCONFIRMED location hint so the model can
    ask "it looks like you might be in California, is that right?" instead of
    a cold "which state are you in?". Requires geoip2fast with a city-level
    database (see _get_geo_reader); returns None (never raises) when the
    dependency, the database, or subdivision data is unavailable, when the IP
    isn't clearly US, or on any lookup error. Callers must treat the value as
    a transient guess: present it to the model as unconfirmed and never
    persist it for anonymous users.
    """
    candidate = _parse_ip_literal(ip_address)
    if candidate is None:
        return None
    reader = _get_geo_reader()
    if reader is None:
        return None
    try:
        result = reader.lookup(candidate)
    except Exception:
        return None
    if result is None:
        return None
    # Require an explicit US result: a missing/empty country code with a
    # subdivision present is unconfirmed data, not a US state.
    country = str(getattr(result, "country_code", "") or "").strip().upper()
    if country != "US":
        return None
    # Probe the field shapes different geoip2fast versions/databases use for
    # subdivision info, on both the result and its nested city object.
    city_obj = getattr(result, "city", None)
    for source in (result, city_obj):
        if source is None:
            continue
        for attr in (
            "subdivision_code",
            "subdivision_name",
            "region_code",
            "region_name",
            "state",
            "state_code",
            "state_name",
        ):
            raw = getattr(source, attr, None)
            if isinstance(raw, str) and raw.strip():
                state = _normalize_state_guess(raw)
                if state:
                    return state
    return None


def tracking_metadata_for_request(
    request: Optional[Union[HttpRequest, "DRFRequest"]],
) -> dict[str, str]:
    """Return Stripe-metadata-safe client provenance (ip/asn) for ``request``.

    Threaded into checkout-session metadata at creation time so an expired
    session -- whose webhook arrives from Stripe, not the user -- can still be
    tied back to the originating client for abandoned-checkout abuse
    investigation. Returns only the populated fields; all values are strings
    because Stripe metadata values must be strings. The full IP is included
    deliberately (see LostStripeSession.ip_address).
    """
    md: dict[str, str] = {}
    if request is None:
        return md
    ip = get_client_ip(request)
    if ip:
        # Bound the client-controlled value (see bound_client_ip) so an
        # over-long/garbage header can't exceed Stripe's 500-char metadata limit
        # (which would break checkout creation) or overflow the
        # LostStripeSession.ip_address column it is later persisted into.
        md["ip_address"] = ip[:CLIENT_IP_MAX_LENGTH]
    asn, asn_name = get_asn_info(ip)
    if asn:
        md["asn"] = asn
    if asn_name:
        md["asn_name"] = asn_name
    return md


@dataclass
class TrackingInfo:
    """Container for request tracking information."""

    user_agent: str = ""
    ip_address: Optional[str] = None
    asn: str = ""
    asn_name: str = ""

    def to_model_kwargs(self) -> dict[str, Any]:
        """Convert tracking information to kwargs for model creation.

        Returns:
            Dictionary with keys: 'user_agent' (str), 'asn' (str),
            'asn_name' (str), 'ip_address' (Optional[str])
        """
        return {
            "user_agent": self.user_agent,
            "asn": self.asn,
            "asn_name": self.asn_name,
            "ip_address": bound_client_ip(self.ip_address),
        }

    def update_model_fields(self, model_instance: HasTrackingFields) -> None:
        """Update tracking fields on a model instance.

        Args:
            model_instance: Object with user_agent, asn, asn_name, and
                ip_address attributes to update
        """
        model_instance.user_agent = self.user_agent
        model_instance.asn = self.asn
        model_instance.asn_name = self.asn_name
        model_instance.ip_address = bound_client_ip(self.ip_address)


def extract_tracking_info(
    request: Optional[Union[HttpRequest, "DRFRequest"]] = None,
    is_professional: bool = False,
) -> TrackingInfo:
    """
    Extract tracking information from a request.

    Args:
        request: HTTP request object
        is_professional: If True, store IP address. Otherwise, only ASN-level info.

    Returns:
        TrackingInfo with user agent, ASN, and optionally IP address
    """
    if request is None:
        return TrackingInfo()

    user_agent = get_user_agent(request)
    ip_address = get_client_ip(request)

    # Get ASN info for privacy-preserving location tracking
    asn, asn_name = get_asn_info(ip_address)

    return TrackingInfo(
        user_agent=user_agent,
        # Only store IP for professionals
        ip_address=ip_address if is_professional else None,
        asn=asn,
        asn_name=asn_name,
    )


def extract_tracking_info_from_scope(
    scope: Optional[dict] = None,
    is_professional: bool = False,
) -> TrackingInfo:
    """
    Extract tracking information from a websocket scope.

    Args:
        scope: Websocket scope dict (from Django Channels)
        is_professional: If True, store IP address. Otherwise, only ASN-level info.

    Returns:
        TrackingInfo with user agent, ASN, and optionally IP address
    """
    if scope is None:
        return TrackingInfo()

    # Extract user agent from headers
    user_agent = ""
    headers = dict(scope.get("headers", []))
    if b"user-agent" in headers:
        user_agent = headers[b"user-agent"].decode("utf-8", errors="ignore")[:500]

    ip_address = get_client_ip_from_scope(scope)

    # Get ASN info for privacy-preserving location tracking
    asn, asn_name = get_asn_info(ip_address)

    return TrackingInfo(
        user_agent=user_agent,
        # Only store IP for professionals
        ip_address=ip_address if is_professional else None,
        asn=asn,
        asn_name=asn_name,
    )
