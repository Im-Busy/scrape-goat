"""ScrapeRouter: multi-engine web scraping orchestrator with progressive escalation.

Fastest-first, automatic fallback:
    1. curl_cffi cached session  (~2s,   ~50MB, no browser)
    2. curl_cffi fresh           (~3s,   ~50MB, TLS impersonation)
    3. Scrapling StealthyFetcher (~15s, ~300MB, CF Turnstile solving)
    4. SeleniumBase UC Mode      (~40s, ~400MB, full browser challenge)
    5. CloakBrowser               (~30s, ~350MB, anti-detect Chromium)
    6. Byparr                   (~60s, Docker, self-hosted anti-bot service)

Anonymous cookie state is task-local; account reuse requires a named profile.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from scrape_goat._bounded_http import validate_limits
from scrape_goat._bounded_route import get_bounded
from scrape_goat._browser_worker import BROWSER_ENGINES, restore_engine_error, run_browser
from scrape_goat._outcome import CleanupDiagnostic
from scrape_goat.classifier import NoAvailableTierError, TierClassifier
from scrape_goat.engines import ENGINE_TIER, ENGINES, _validate_response
from scrape_goat.errors import (
    EngineNotAvailableError,
    NetworkError,
    RetryInfo,
    ScrapeError,
    ScrapeResultError,
)
from scrape_goat.parsers import ParseResult, parse
from scrape_goat.profile_browser import fetch_profile
from scrape_goat.profiles import ProfileStore, SessionInteractionRequired
from scrape_goat.session import RobotsCache, RungCache, SessionCache

logger = logging.getLogger("scrape_router")


class _DefaultProxy(str):
    pass


_DEFAULT_PROXY = _DefaultProxy()


def _env_flag(name: str, default: bool) -> bool:
    return os.environ.get(name, str(int(default))).lower() in ("1", "true", "yes")


def validate_url(url: str) -> None:
    """Reject malformed/non-HTTP URLs before any network or browser work."""
    parsed = urlparse(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or any(char.isspace() for char in url)
    ):
        raise ValueError("URL must be an absolute http:// or https:// URL with a host")
    _ = parsed.port  # urlparse delays invalid-port validation until this access.


def _validate_cache_directory(cache_dir: str | Path | None) -> Path:
    if cache_dir is None:
        raise ValueError("cache_dir is required for a bounded anonymous request")
    path = Path(cache_dir)
    if not path.is_absolute():
        raise ValueError("cache_dir must be an absolute path")
    try:
        info = path.lstat()
    except OSError:
        raise ValueError("cache_dir must be an existing ordinary directory") from None
    reparse_point = bool(getattr(info, "st_file_attributes", 0) & 0x400)
    if not stat.S_ISDIR(info.st_mode) or path.is_symlink() or reparse_point:
        raise ValueError("cache_dir must be an existing ordinary directory")
    return path


def _validate_bounded_request(
    url: str,
    max_tier: int,
    cache_dir: str | Path | None,
    *,
    session: str,
    session_scope: str | None,
    require_auth: bool,
    tier: int | None = None,
    classifier_level: int | None = None,
) -> Path:
    if type(max_tier) is not int or max_tier not in (1, 2):
        raise ValueError("max_tier must be the integer 1 or 2")
    cache_root = _validate_cache_directory(cache_dir)
    if require_auth:
        raise SessionInteractionRequired(
            "authentication_required", "An anonymous HTTP request cannot require authentication"
        )
    if session != "none" or session_scope is not None:
        raise SessionInteractionRequired(
            "selection_required", "Use session='none' without a session scope"
        )
    validate_url(url)
    parsed = urlparse(url)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("userinfo is not permitted in a bounded anonymous URL")
    for name, value in (("tier", tier), ("classifier_level", classifier_level)):
        if value is not None and (type(value) is not int or value < 1 or value > max_tier):
            raise ValueError(f"{name} must be an integer from 1 to max_tier")
    return cache_root


# Engine name -> 0-based index in ENGINES
_ENGINE_INDEX: dict[str, int] = {name: i for i, (name, _) in enumerate(ENGINES)}
_LOCAL_BROWSER_CALLS = {name: fn for name, fn in ENGINES if name in BROWSER_ENGINES}


def _parse_result(html: str, url: str = "") -> ParseResult | None:
    """Wrap parse() so router post-processing never raises."""
    try:
        return parse(html, url=url)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class ScrapeResult:
    """Successful scrape result."""

    html: str
    status_code: int
    source: str  # engine name that succeeded
    cached: bool = False
    cookies: list[dict] = field(default_factory=list)
    elapsed_ms: float = 0.0
    blocked_reason: str | None = None  # set when blocked by robots
    parsed: ParseResult | None = None  # post-processed via Scrapling/BS4
    retry_history: list[RetryInfo] = field(default_factory=list)
    user_agent: str = ""
    session_profile: str | None = None
    cleanup_confirmed: bool | None = None
    worker_reusable: bool = False
    cleanup_diagnostic: CleanupDiagnostic | None = None

    @property
    def ok(self) -> bool:
        return self.content_valid

    @property
    def content_valid(self) -> bool:
        return 200 <= self.status_code < 300 and bool(self.html)


# ---------------------------------------------------------------------------
# ScrapeRouter
# ---------------------------------------------------------------------------


@dataclass
class ScrapeRouter:
    """Unified HTTP client that automatically routes through 6 bypass engines.

    Usage:
        router = ScrapeRouter()
        result = router.get("https://site-behind-cloudflare.com")
        if result.ok:
            print(result.html)

        # All engines exhausted — get structured error:
        err = router.get("https://blocked.example.com")
        if not err.ok:
            print(err.error.url, err.error.tier, err.error.engine)

    Config:
        proxy: SOCKS/HTTP proxy URL
        byparr_url: Byparr service endpoint, FlareSolverr-compatible
            (default http://localhost:8191/v1 — Byparr must be running)
        session_max_age: cache TTL in seconds (default 6 hours)
        cache_dir: custom session cache directory
        headless: run browser engines headless (default True)
        timeout: per-engine timeout in seconds (default 30)
        respect_robots: check robots.txt before scraping (default True)
        respect_crawl_delay: honor Crawl-delay directives (default False)
    """

    proxy: str | None = _DEFAULT_PROXY
    byparr_url: str = "http://localhost:8191/v1"
    session_max_age: int = 6 * 3600
    cache_dir: str | Path | None = None
    headless: bool = True
    timeout: int = 30
    respect_robots: bool = field(
        default_factory=lambda: _env_flag("SCRAPE_GOAT_RESPECT_ROBOTS", True)
    )
    respect_crawl_delay: bool = field(
        default_factory=lambda: _env_flag("SCRAPE_GOAT_RESPECT_CRAWL_DELAY", False)
    )
    classifier_level: int | None = None  # override classifier; None = use classifier
    user_agent: str = field(default_factory=lambda: os.environ.get("SCRAPE_GOAT_UA", ""))
    deferred_engines: dict[str, str] = field(default_factory=dict)
    session: str = "auto"
    session_scope: str | None = None
    require_auth: bool = False
    profile_store: ProfileStore | None = None
    max_tier: int | None = None
    max_requests: int | None = None
    max_redirects: int | None = None
    max_retries: int | None = None
    tier_ceiling: int | None = None
    _last_retest_candidates: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        if isinstance(self.timeout, bool) or not isinstance(self.timeout, int) or self.timeout <= 0:
            raise ValueError("timeout must be a positive integer in seconds")
        validate_limits(self.max_requests, self.max_redirects, self.max_retries)
        if self.max_tier is None and any(
            value is not None for value in (self.max_requests, self.max_redirects, self.max_retries)
        ):
            raise ValueError("Request limits require max_tier 1 or 2")
        if self.tier_ceiling is not None and (
            type(self.tier_ceiling) is not int or not 1 <= self.tier_ceiling <= (self.max_tier or 6)
        ):
            raise ValueError("tier must be an integer within the engine ceiling")
        if self.max_tier is not None:
            if type(self.max_tier) is not int or self.max_tier not in (1, 2):
                raise ValueError("max_tier must be the integer 1 or 2")
            self.cache_dir = _validate_cache_directory(self.cache_dir)
            if self.require_auth:
                raise SessionInteractionRequired(
                    "authentication_required",
                    "An anonymous HTTP request cannot require authentication",
                )
            if self.session != "none" or self.session_scope is not None:
                raise SessionInteractionRequired(
                    "selection_required", "Use session='none' without a session scope"
                )
            if self.proxy is not None and self.proxy is not _DEFAULT_PROXY:
                raise ValueError("Bounded anonymous HTTP does not allow an outbound proxy")
            self.proxy = None
            self.user_agent = ""
            if self.classifier_level is not None and (
                type(self.classifier_level) is not int
                or self.classifier_level < 1
                or self.classifier_level > self.max_tier
            ):
                raise ValueError("classifier_level must be from 1 to max_tier")
        elif self.proxy is _DEFAULT_PROXY:
            self.proxy = os.environ.get("SCRAPE_GOAT_PROXY")
        if self.classifier_level is not None and (
            type(self.classifier_level) is not int
            or not 1 <= self.classifier_level <= (self.tier_ceiling or 6)
        ):
            raise ValueError("classifier_level must be an integer within the engine ceiling")
        unknown = set(self.deferred_engines) - set(ENGINE_TIER)
        if unknown:
            raise ValueError(f"Unknown deferred engine: {sorted(unknown)}")
        self.deferred_engines = dict(self.deferred_engines)
        ceiling = self.tier_ceiling or self.max_tier
        if ceiling is not None:
            for name, tier in ENGINE_TIER.items():
                if tier > ceiling:
                    self.deferred_engines.setdefault(
                        name,
                        f"Outside anonymous HTTP ceiling max_tier={ceiling}"
                        if self.max_tier is not None
                        else f"Outside engine ceiling tier={ceiling}",
                    )
        if self.cache_dir is not None:
            self.cache_dir = Path(self.cache_dir)
        self._session_cache = SessionCache(
            cache_dir=self.cache_dir,
            max_age=self.session_max_age,
            persistent=False,
        )
        self._rung_cache = RungCache(cache_dir=self.cache_dir, persistent=False)
        self._robots_cache = RobotsCache(cache_dir=self.cache_dir)
        self._classifier = TierClassifier()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get(self, url: str, force_fresh: bool = False) -> ScrapeResult | ScrapeResultError:
        """Fetch a URL through the escalation chain.

        Args:
            url: Target URL
            force_fresh: Skip rung cache and solve from scratch

        Returns:
            ScrapeResult with html, status_code, source engine, and timing.
            ScrapeResultError(ok=False) when every tier is exhausted.
            Never returns None.
        """
        import time as _time

        validate_url(url)
        if self.max_tier is not None:
            parsed = urlparse(url)
            if parsed.username is not None or parsed.password is not None:
                raise ValueError("userinfo is not permitted in a bounded anonymous URL")
        store = None if self.max_tier is not None else self.profile_store or ProfileStore()
        selected = (
            store.resolve(
                url,
                self.session,
                scope=self.session_scope,
                require_auth=self.require_auth,
            )
            if store is not None
            else None
        )
        if selected and (self.classifier_level is not None or self.tier_ceiling or self.proxy):
            raise ValueError(
                "Named sessions use local Playwright only; tier/proxy overrides are not supported"
            )
        if selected is not None:
            assert store is not None
            # Missing/invalid profile errors precede even an unauthenticated robots request.
            with store.lease(selected, url):
                pass
        self._last_retest_candidates = dict(self.deferred_engines)
        domain = urlparse(url).netloc
        start = _time.perf_counter()
        if selected is None:
            logger.info("GET %s", url)

        # -- Step 0 (pre-engine): robots.txt gate --
        if self.max_tier is None and self.respect_robots:
            can_fetch = self._robots_cache.can_fetch(url, user_agent="*")
            if can_fetch is False:
                logger.debug("Robots.txt disallows %s — returning 403", url)
                return ScrapeResult(
                    html="",
                    status_code=403,
                    source="blocked-by-robots",
                    blocked_reason="robots.txt disallows this path",
                    elapsed_ms=(_time.perf_counter() - start) * 1000,
                )

        # -- Optional crawl-delay throttle --
        if self.max_tier is None and self.respect_crawl_delay:
            delay = self._robots_cache.crawl_delay(url, user_agent="*")
            if delay is not None and delay > 0:
                logger.debug("Crawl-delay %.2fs for %s — sleeping", delay, domain)
                _time.sleep(delay)

        if selected is not None:
            assert store is not None
            try:
                page = fetch_profile(store, selected, url, timeout=self.timeout)
            except SessionInteractionRequired:
                raise
            return ScrapeResult(
                html=page.html,
                status_code=page.status,
                source="session-playwright",
                session_profile=selected,
                elapsed_ms=(_time.perf_counter() - start) * 1000,
                parsed=_parse_result(page.html, ""),
                cleanup_confirmed=page.cleanup_confirmed,
                cleanup_diagnostic=page.cleanup_diagnostic,
            )

        config = {
            "url": url,
            "proxy": self.proxy,
            "headless": self.headless,
            "timeout": self.timeout,
            "byparr_url": self.byparr_url,
            "user_agent": self.user_agent,
        }

        # -- Step 0b: determine starting tier from classifier --
        _classifier_context: dict = {
            "prior_tiers_failed": [ENGINE_TIER[name] for name in self.deferred_engines],
        }
        if self.max_tier is None and self.respect_robots:
            robots_allowed = self._robots_cache.can_fetch(url, user_agent="*")
            _classifier_context["robots_restricted"] = robots_allowed is False
        if self.classifier_level is not None:
            remaining = [
                tier
                for name, tier in ENGINE_TIER.items()
                if tier >= self.classifier_level and name not in self.deferred_engines
            ]
            _starting_tier_override = min(remaining, default=0)
        else:
            try:
                _starting_tier_override = self._classifier.predict(url, _classifier_context)
            except NoAvailableTierError:
                if self.max_tier is not None:
                    return ScrapeResultError(
                        error=EngineNotAvailableError(
                            url=url,
                            tier=self.max_tier + 1,
                            engine="none",
                            message=(
                                "Classifier selected no available engine within "
                                f"anonymous HTTP ceiling max_tier={self.max_tier}"
                            ),
                        ),
                        tier=self.max_tier + 1,
                    )
                _starting_tier_override = 0
            except Exception:
                _starting_tier_override = 1

        if not _starting_tier_override:
            return ScrapeResultError(
                error=EngineNotAvailableError(
                    url=url,
                    tier=0,
                    engine="none",
                    message=(
                        "All compatible engines are deferred; test again if necessary in the future"
                    ),
                )
            )
        ceiling = self.tier_ceiling or self.max_tier
        if ceiling is not None and _starting_tier_override > ceiling:
            return ScrapeResultError(
                error=EngineNotAvailableError(
                    url=url, tier=ceiling, engine="none", message="No engine within tier ceiling"
                )
            )
        if self.max_tier is not None:
            return get_bounded(self, url, _starting_tier_override, start)
        _target_engine = {
            1: "curl_cffi_cached",
            2: "curl_cffi_fresh",
            3: "scrapling",
            4: "seleniumbase",
            5: "cloakbrowser",
            6: "byparr",
        }.get(_starting_tier_override)
        _engine_start_index = 0
        if _target_engine:
            _engine_start_index = _ENGINE_INDEX.get(_target_engine, 0)

        # -- Build the retry history as we go --
        retry_history: list[RetryInfo] = []
        attempt_counter = 1

        def _record(
            engine_name: str,
            tier: int,
            err: ScrapeError | None,
            elapsed_ms: float,
        ) -> None:
            if err is not None:
                self._last_retest_candidates[engine_name] = type(err).__name__
            retry_history.append(
                RetryInfo(
                    attempt=attempt_counter,
                    engine=engine_name,
                    tier=tier,
                    error=err,
                    elapsed_ms=elapsed_ms,
                )
            )

        # -- Step 1: rung cache (winning engine + state from last successful run) --
        if not force_fresh and self.classifier_level is None:
            rung = self._rung_cache.load(domain)
            if (
                rung
                and rung.engine not in self.deferred_engines
                and (ceiling is None or ENGINE_TIER.get(rung.engine, 7) <= ceiling)
            ):
                logger.debug("RungCache hit: trying %s directly...", rung.engine)
                t0 = _time.perf_counter()
                rung_result = self._call_engine(
                    rung.engine,
                    _record,
                    t0,
                    attempt_counter,
                    **{**config, "user_agent": self.user_agent or rung.user_agent},
                    cookies=rung.cookies,
                )
                attempt_counter += 1
                if isinstance(rung_result, ScrapeResult):
                    if rung_result.cleanup_confirmed is False:
                        self._rung_cache.evict(domain)
                    rung_result.cached = True
                    rung_result.retry_history = retry_history
                    rung_result.elapsed_ms = (_time.perf_counter() - start) * 1000
                    return rung_result
                self._rung_cache.evict(domain)
                if rung_result.cleanup_confirmed is False:
                    rung_result.retry_history = retry_history
                    return rung_result

        # -- Step 2: cached session via curl_cffi (only when starting tier <= 1) --
        if (
            not force_fresh
            and _starting_tier_override <= 1
            and "curl_cffi_cached" not in self.deferred_engines
            and not any(item.engine == "curl_cffi_cached" for item in retry_history)
        ):
            session = self._session_cache.load(domain)
            if session:
                logger.debug("Tier 1: curl_cffi cached (age: %.0fs)", session.age_seconds)
                t0 = _time.perf_counter()
                cached_result = self._call_engine(
                    "curl_cffi_cached",
                    _record,
                    t0,
                    attempt_counter,
                    **{**config, "user_agent": self.user_agent or session.user_agent},
                    cookies=session.cookies,
                )
                attempt_counter += 1
                if isinstance(cached_result, ScrapeResult):
                    cached_result.cached = True
                    cached_result.retry_history = retry_history
                    cached_result.elapsed_ms = (_time.perf_counter() - start) * 1000
                    return cached_result
                logger.debug("Cached session invalid, escalating...")

        # -- Step 3: full escalation ladder --
        last_error: ScrapeError | None = retry_history[-1].error if retry_history else None
        last_tier = retry_history[-1].tier if retry_history else 0

        for _i, (engine_name, engine_fn) in enumerate(ENGINES):
            if engine_name in self.deferred_engines:
                continue
            if ceiling is not None and ENGINE_TIER.get(engine_name, 7) > ceiling:
                continue
            if ENGINE_TIER.get(engine_name, _i + 1) < _starting_tier_override:
                continue  # skip engines below the starting tier
            if any(item.engine == engine_name for item in retry_history):
                continue  # cached attempts also count; never retry a failed method here

            logger.debug("Trying %s...", engine_name)
            t0 = _time.perf_counter()
            result = self._call_engine(engine_name, _record, t0, attempt_counter, **config)
            attempt_counter += 1

            if isinstance(result, ScrapeResult):
                if result.cleanup_confirmed is not False:
                    self._rung_cache.save(domain, engine_name, result.cookies, result.user_agent)
                    if result.cookies:
                        self._session_cache.save(domain, result.cookies, result.user_agent)
                result.retry_history = retry_history
                result.elapsed_ms = (_time.perf_counter() - start) * 1000
                return result

            # Engine returned an error — record it and continue
            if isinstance(result, ScrapeResultError) and result.error is not None:
                if result.cleanup_confirmed is False:
                    result.retry_history = retry_history
                    return result
                last_error = result.error
                last_tier = ENGINE_TIER.get(engine_name, _i + 1)

        # -- All engines exhausted --
        logger.error("All engines failed for %s", url)
        return ScrapeResultError(
            ok=False,
            error=last_error,
            tier=last_tier,
            retry_history=retry_history,
        )

    def scrape(self, url: str) -> ScrapeResult | ScrapeResultError:
        """Alias for get().  Returns ScrapeResult or ScrapeResultError, never None."""
        return self.get(url, force_fresh=False)

    def engine_plan(self) -> dict[str, Any]:
        """Separate active setup from deferred/last-attempt retest candidates."""
        candidates = {**self.deferred_engines, **self._last_retest_candidates}
        return {
            "active": [name for name, _ in ENGINES if name not in candidates],
            "retest_later": [
                {
                    "engine": name,
                    "reason": reason,
                    "recommendation": "Test again if necessary in the future",
                }
                for name, reason in candidates.items()
            ],
        }

    def available_engines(self) -> list[str]:
        """Return engines with importable clients, not verified browser/service readiness."""
        available = []
        from scrape_goat.engines import (
            HAS_CLOAKBROWSER,
            HAS_CURL_CFFI,
            HAS_REQUESTS,
            HAS_SCRAPLING,
            HAS_SELENIUMBASE,
        )

        if HAS_CURL_CFFI:
            available.extend(["curl_cffi_cached", "curl_cffi_fresh"])
        if HAS_SCRAPLING:
            available.append("scrapling")
        if HAS_SELENIUMBASE:
            available.append("seleniumbase")
        if HAS_CLOAKBROWSER:
            available.append("cloakbrowser")
        if HAS_REQUESTS:
            available.append("byparr")
        return [name for name in available if name not in self.deferred_engines]

    @staticmethod
    def engine_status() -> dict[str, bool]:
        """Report import flags without constructing a router or its caches."""
        from scrape_goat.engines import (
            HAS_CLOAKBROWSER,
            HAS_CURL_CFFI,
            HAS_REQUESTS,
            HAS_SCRAPLING,
            HAS_SELENIUMBASE,
        )

        return {
            "curl_cffi_cached": HAS_CURL_CFFI,
            "curl_cffi_fresh": HAS_CURL_CFFI,
            "scrapling": HAS_SCRAPLING,
            "seleniumbase": HAS_SELENIUMBASE,
            "cloakbrowser": HAS_CLOAKBROWSER,
            "byparr": HAS_REQUESTS,
        }

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _call_engine(
        self,
        engine_name: str,
        _record: Callable[[str, int, ScrapeError | None, float], None],
        t0: float,
        attempt: int,
        **config: Any,
    ) -> ScrapeResult | ScrapeResultError:
        """Call the named engine and return ScrapeResult or ScrapeResultError.

        Never returns None.  EngineNotAvailableError and other ScrapeErrors
        raised by the engine are caught here and turned into ScrapeResultError.
        """
        import time as _time

        tier = ENGINE_TIER.get(engine_name, 0)

        for name, fn in ENGINES:
            if name == engine_name:
                worker = None
                try:
                    if _LOCAL_BROWSER_CALLS.get(name) is fn:
                        worker = run_browser(name, config, float(config.get("timeout", 30)) + 15)
                        if "error" in worker.payload:
                            raise restore_engine_error(
                                config.get("url", ""), tier, name, worker.payload["error"]
                            )
                        raw = worker.payload["result"]
                    else:
                        raw = fn(**config)
                    if not isinstance(raw, dict):
                        raise NetworkError(
                            url=config.get("url", ""),
                            tier=tier,
                            engine=engine_name,
                            message="Engine returned a non-dict result",
                        )
                    _validate_response(
                        config.get("url", ""),
                        engine_name,
                        raw.get("html", ""),
                        raw.get("status_code", 0),
                    )
                except ScrapeError as e:
                    e.tier = tier  # ensure tier is always set
                    _record(engine_name, tier, e, (_time.perf_counter() - t0) * 1000)
                    return ScrapeResultError(
                        ok=False,
                        error=e,
                        tier=tier,
                        retry_history=[],
                        cleanup_confirmed=worker.cleanup_confirmed if worker else None,
                        cleanup_diagnostic=worker.cleanup_diagnostic if worker else None,
                    )
                except Exception as e:
                    # Wrap unexpected exceptions as NetworkError
                    err = NetworkError(
                        url=config.get("url", ""),
                        tier=tier,
                        engine=engine_name,
                        message=str(e),
                    )
                    err.__cause__ = e
                    _record(engine_name, tier, err, (_time.perf_counter() - t0) * 1000)
                    return ScrapeResultError(
                        ok=False,
                        error=err,
                        tier=tier,
                        retry_history=[],
                        cleanup_confirmed=worker.cleanup_confirmed if worker else None,
                        cleanup_diagnostic=worker.cleanup_diagnostic if worker else None,
                    )

                # Success — coerce engine dict to ScrapeResult
                elapsed_ms = (_time.perf_counter() - t0) * 1000
                _record(engine_name, tier, None, elapsed_ms)
                return ScrapeResult(
                    html=raw.get("html", ""),
                    status_code=raw.get("status_code", 200),
                    source=engine_name,
                    cookies=raw.get("cookies_raw", []),
                    user_agent=raw.get("user_agent", ""),
                    elapsed_ms=elapsed_ms,
                    parsed=_parse_result(raw.get("html", ""), config.get("url", "")),
                    cleanup_confirmed=worker.cleanup_confirmed if worker else None,
                    cleanup_diagnostic=worker.cleanup_diagnostic if worker else None,
                )

        # Unknown engine name — return ScrapeResultError
        unavailable = EngineNotAvailableError(
            url=config.get("url", ""),
            tier=tier,
            engine=engine_name,
            message=f"Unknown engine: {engine_name}",
        )
        _record(engine_name, tier, unavailable, 0.0)
        return ScrapeResultError(
            ok=False,
            error=unavailable,
            tier=tier,
            retry_history=[],
        )


# ---------------------------------------------------------------------------
# Smoke tests — run with:  python -m scrape_goat.router
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    print("scrape-goat router module — no CLI entry here.")
    print("Run tests: uv run pytest tests/")
    print("Run CLI:  uv run python -m scrape_goat --help")
