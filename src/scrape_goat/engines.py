"""Six standalone engine implementations for ScrapeRouter.

Each engine follows the same contract:
    takes (url: str, **config) -> dict
    raises ScrapeError on failure (never returns None)

The dict shape: {"html": str, "status_code": int, "cookies_raw": list[dict],
                 "user_agent": str}

Engines raise typed errors defined in errors.py instead of returning None:
- EngineNotAvailableError — library / binary not installed
- NetworkError             — DNS, timeout, connection refused, TLS error
- HttpError               — non-2xx response
- BlockedError            — 403 / 451 / captcha wall
- RateLimitError          — 429 with Retry-After
"""

from __future__ import annotations

# These imports remain live patch points used by the private tier bodies.
import asyncio  # noqa: F401
import logging
import sys
import time  # noqa: F401
from collections.abc import Mapping
from contextlib import redirect_stdout  # noqa: F401
from threading import Lock
from types import ModuleType
from typing import TYPE_CHECKING, Any, Protocol, TypedDict, cast  # noqa: F401

if TYPE_CHECKING:
    from curl_cffi.requests import Session

from scrape_goat import (
    _engine_byparr,
    _engine_cloak,
    _engine_curl,
    _engine_scrapling,
    _engine_selenium,
)
from scrape_goat.errors import (
    BlockedError,
    EngineNotAvailableError,
    HttpError,
    NetworkError,
    RateLimitError,
    ScrapeError,
)

logger = logging.getLogger("scrape_router.engines")

# Tier bodies resolve dependencies through the same live module as public callers.
_ENGINE_FACADE = sys.modules[__name__]

# redirect_stdout mutates process-global state. Concurrent MCP worker threads
# must not overlap its save/restore operations during driver construction.
_SELENIUMBASE_STARTUP_LOCK = Lock()

# ---------------------------------------------------------------------------
# Engine -> tier mapping
# ---------------------------------------------------------------------------
ENGINE_TIER: dict[str, int] = {
    "curl_cffi_cached": 1,
    "curl_cffi_fresh": 2,
    "scrapling": 3,
    "seleniumbase": 4,
    "cloakbrowser": 5,
    "byparr": 6,
}


# ---------------------------------------------------------------------------
# Import guards
# ---------------------------------------------------------------------------
curl_requests: ModuleType | None
try:
    from curl_cffi import requests as _curl_requests

    curl_requests = _curl_requests
    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False
    curl_requests = None

requests: ModuleType | None
try:
    import requests as _requests

    requests = _requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False
    requests = None

try:
    from scrapling.fetchers import StealthyFetcher as _StealthyFetcher

    StealthyFetcher: type[_StealthyFetcher] | None = _StealthyFetcher
    HAS_SCRAPLING = True
except ImportError:
    HAS_SCRAPLING = False
    StealthyFetcher = None

try:
    from seleniumbase import Driver

    HAS_SELENIUMBASE = True
except ImportError:
    HAS_SELENIUMBASE = False
    Driver = None

try:
    from cloakbrowser import launch as _cloakbrowser_launch

    HAS_CLOAKBROWSER = True
except ImportError:
    HAS_CLOAKBROWSER = False
    _cloakbrowser_launch = None

# ---------------------------------------------------------------------------
# Cloudflare detection
# ---------------------------------------------------------------------------
CF_BLOCK_SIGNALS = (
    "Just a moment...",
    "Enable JavaScript and cookies to continue",
    "Checking if the site connection is secure",
    "Verify you are human",
    "cf-challenge",
    "window._cf_chl_opt",
)


class EngineResult(TypedDict):
    """Normalized engine output; SDK-specific cookie attributes remain extensible."""

    html: str
    status_code: int
    cookies_raw: list[dict[str, Any]]
    user_agent: str


class Engine(Protocol):
    """Registry callable accepting a URL plus engine-specific optional settings."""

    def __call__(self, url: str, **config: Any) -> EngineResult: ...


def _is_cloudflare_block(text: str, status_code: int) -> bool:
    if status_code in (403, 503):
        return True
    if not text:
        return True
    return any(kw in text for kw in CF_BLOCK_SIGNALS)


def _extract_domain(url: str) -> str:
    from urllib.parse import urlparse

    return urlparse(url).netloc


def _validate_response(
    url: str, engine: str, html: str, status: int, headers: Mapping[str, str] | None = None
) -> None:
    """Reject HTTP errors, challenge pages and empty bodies before caching."""
    tier = ENGINE_TIER.get(engine, 0)
    if status == 429:
        try:
            retry_after = int((headers or {}).get("Retry-After", ""))
        except (TypeError, ValueError):
            retry_after = None
        raise RateLimitError(
            url=url, tier=tier, engine=engine, message="HTTP 429", retry_after=retry_after
        )
    if status in (403, 451) or (html and any(kw in html for kw in CF_BLOCK_SIGNALS)):
        raise BlockedError(
            url=url,
            tier=tier,
            engine=engine,
            message="Access denied or challenge page",
            status_code=status,
            block_type="cloudflare"
            if any(kw in html for kw in CF_BLOCK_SIGNALS)
            else "access-denied",
        )
    if not 200 <= status < 300:
        raise HttpError(
            url=url, tier=tier, engine=engine, message=f"HTTP {status}", status_code=status
        )
    if not html or not html.strip():
        raise NetworkError(url=url, tier=tier, engine=engine, message="Empty response body")


def _browser_failure(url: str, engine: str, exc: Exception) -> ScrapeError:
    """Distinguish a missing runtime from a failed request."""
    message = str(exc)
    missing = isinstance(exc, (ImportError, FileNotFoundError)) or any(
        text in message.lower()
        for text in (
            "executable doesn't exist",
            "cannot find chrome binary",
            "browser not found",
            "chromedriver download required",
            "binary not found",
        )
    )
    error_type = EngineNotAvailableError if missing else NetworkError
    return error_type(url=url, tier=ENGINE_TIER[engine], engine=engine, message=message)


# ---------------------------------------------------------------------------
# Tier 1: curl_cffi with cached session (~2s, no browser)
# ---------------------------------------------------------------------------
def engine_curl_cffi_cached(
    url: str,
    cookies: list[dict] | None = None,
    user_agent: str = "",
    proxy: str | None = None,
    timeout: int = 30,
    **__: Any,
) -> EngineResult:
    return _engine_curl.engine_curl_cffi_cached(
        _ENGINE_FACADE, url, cookies, user_agent, proxy, timeout
    )


# ---------------------------------------------------------------------------
# Tier 2: curl_cffi fresh (Chrome impersonation, no cache)
# ---------------------------------------------------------------------------
def engine_curl_cffi_fresh(
    url: str,
    proxy: str | None = None,
    timeout: int = 30,
    user_agent: str = "",
    **__: Any,
) -> EngineResult:
    return _engine_curl.engine_curl_cffi_fresh(_ENGINE_FACADE, url, proxy, timeout, user_agent)


# ---------------------------------------------------------------------------
# Tier 3: Scrapling StealthyFetcher (built-in CF Turnstile solving)
# ---------------------------------------------------------------------------
def engine_scrapling(
    url: str,
    headless: bool = True,
    timeout: int = 30,
    proxy: str | None = None,
    cookies: list[dict] | None = None,
    user_agent: str = "",
    **__: Any,
) -> EngineResult:
    return _engine_scrapling.engine_scrapling(
        _ENGINE_FACADE, url, headless, timeout, proxy, cookies, user_agent
    )


# ---------------------------------------------------------------------------
# Tier 4: SeleniumBase UC Mode (full browser challenge solve)
# ---------------------------------------------------------------------------
def engine_seleniumbase(
    url: str,
    timeout: int = 30,
    headless: bool = True,
    proxy: str | None = None,
    user_agent: str = "",
    **__: Any,
) -> EngineResult:
    return _engine_selenium.engine_seleniumbase(
        _ENGINE_FACADE, url, timeout, headless, proxy, user_agent
    )


# ---------------------------------------------------------------------------
# Tier 5: CloakBrowser (anti-detect Chromium, source-level stealth patches)
# ---------------------------------------------------------------------------
CLOAKBROWSER_INSTALL_MSG = (
    "cloakbrowser is not installed. "
    "Run: uv add cloakbrowser  "
    "Or: pip install cloakbrowser  "
    "CloakBrowser is a source-level stealth Chromium — "
    "see https://github.com/CloakHQ/CloakBrowser"
)


def engine_cloakbrowser(
    url: str,
    headless: bool = True,
    timeout: int = 30,
    proxy: str | None = None,
    headers: dict | None = None,
    cookies: list[dict] | None = None,
    user_agent: str = "",
    stealth: bool = True,
    **__: Any,
) -> EngineResult:
    """Tier 5: CloakBrowser stealth Chromium.

    CloakBrowser is a drop-in Playwright replacement backed by a
    custom Chromium binary with 70+ source-level fingerprint patches.
    No JS injection needed — ``navigator.webdriver``, canvas, WebGL,
    WebRTC, and automation signals are patched in C++.

    Config fields supported:
        headless  : run headless (default True)
        timeout   : navigation timeout in seconds (default 30)
        proxy     : HTTP/SOCKS5 proxy URL, e.g.  http://user:pass@host:port
        headers   : extra HTTP headers as dict
        cookies   : list of {name, value} dicts to set before navigation
        stealth   : enable stealth mode (default True; CloakBrowser is always
                    stealthy, this flag is kept for API compatibility)

    Raises EngineNotAvailableError if CloakBrowser is not installed.
    Raises NetworkError on browser / navigation failures.
    """
    return _engine_cloak.engine_cloakbrowser(
        _ENGINE_FACADE, url, headless, timeout, proxy, headers, cookies, user_agent, stealth
    )


# ---------------------------------------------------------------------------
# Tier 6: Byparr (self-hosted Docker anti-bot service, FlareSolverr-compatible)
# ---------------------------------------------------------------------------
BYPARR_AVAILABLE = HAS_REQUESTS  # Client import only; does not prove service readiness.
BYPARR_RESPONSE_GRACE_SECONDS = 30


def engine_byparr(
    url: str,
    byparr_url: str = "http://localhost:8191/v1",
    timeout: int = 70,
    proxy: str | None = None,
    **__: Any,
) -> EngineResult:
    """Fetch through Byparr; never label a curl fallback as a Byparr success."""
    return _engine_byparr.engine_byparr(_ENGINE_FACADE, url, byparr_url, timeout, proxy)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _extract_curl_cffi_cookies(session: Session) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for c in session.cookies.jar:
        if hasattr(c, "name"):
            result.append(
                {
                    "name": c.name,
                    "value": c.value,
                    "domain": c.domain,
                    "path": c.path,
                    "secure": c.secure,
                }
            )
        elif isinstance(c, dict):
            result.append({"name": c.get("name", ""), "value": c.get("value", "")})
    return result


def _browser_cookies(cookies: list[dict] | None, url: str) -> list[dict]:
    """Supply an origin for legacy name/value cookies accepted by the public API."""
    normalized = []
    for cookie in cookies or []:
        item = {
            k: v
            for k, v in cookie.items()
            if k
            in (
                "name",
                "value",
                "url",
                "domain",
                "path",
                "secure",
                "httpOnly",
                "sameSite",
                "expires",
            )
        }
        if not item.get("domain") and not item.get("url"):
            item.pop("domain", None)
            item.pop("path", None)
            item["url"] = url
        elif item.get("domain"):
            item.setdefault("path", "/")
        normalized.append(item)
    return normalized


# ---------------------------------------------------------------------------
# Engine registry (ordered by priority — fastest/lightest first)
# ---------------------------------------------------------------------------
ENGINES: list[tuple[str, Engine]] = [
    ("curl_cffi_cached", engine_curl_cffi_cached),
    ("curl_cffi_fresh", engine_curl_cffi_fresh),
    ("scrapling", engine_scrapling),
    ("seleniumbase", engine_seleniumbase),
    ("cloakbrowser", engine_cloakbrowser),
    ("byparr", engine_byparr),
]
