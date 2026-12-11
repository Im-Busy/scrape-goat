"""Per-domain session cache for Cloudflare sessions + per-domain rung cache.

Also includes RobotsCache for robots.txt rules with per-host TTL caching.
"""

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

logger = logging.getLogger("scrape_router.session")

DEFAULT_CACHE_DIR = Path.home() / ".scrape_goat_cache"
DEFAULT_RUNG_CACHE_DIR = Path.home() / ".scrape_goat_rung_cache"
DEFAULT_ROBOTS_CACHE_DIR = Path.home() / ".scrape_goat_robots_cache"

# Tiers that carry state (cookies + UA) and can be re-run from cache.
# Tiers 4-6 (SeleniumBase, CloakBrowser, Byparr) are stateless/run-once.
STATEFUL_ENGINES = frozenset({"curl_cffi_cached", "curl_cffi_fresh", "scrapling"})


def _canonical_key(key: str) -> str:
    """Normalize host/origin case without discarding punctuation, ports or schemes."""
    return key.lower()


def _cache_path(directory: Path, prefix: str, key: str) -> Path:
    """Version the filename so ambiguous legacy records are never reused."""
    digest = hashlib.sha256(_canonical_key(key).encode("utf-8")).hexdigest()
    return directory / f"{prefix}_v2_{digest}.json"


class _RobotsRules(Protocol):
    """The Protego operations used by the fail-open cache."""

    def can_fetch(self, url: str, user_agent: str) -> bool: ...

    def crawl_delay(self, user_agent: str) -> float | None: ...


@dataclass
class CachedSession:
    cookies: list[dict]
    user_agent: str
    timestamp: float
    domain: str

    @property
    def age_seconds(self) -> float:
        return time.time() - self.timestamp


@dataclass
class RungEntry:
    """The winning rung for a domain: engine name + state needed to re-run it."""

    engine: str
    cookies: list[dict]
    user_agent: str
    timestamp: float

    @property
    def age_seconds(self) -> float:
        return time.time() - self.timestamp


class SessionCache:
    """Domain-scoped Cloudflare session persistence."""

    def __init__(
        self,
        cache_dir: str | Path | None = None,
        max_age: int = 6 * 3600,
        *,
        persistent: bool = True,
    ):
        self._dir = Path(cache_dir) if cache_dir is not None else DEFAULT_CACHE_DIR
        self.persistent = persistent
        self._memory: dict[str, CachedSession] = {}
        if persistent:
            self._dir.mkdir(parents=True, exist_ok=True)
        self.max_age = max_age

    def load(self, domain: str) -> CachedSession | None:
        if not self.persistent:
            session = self._memory.get(_canonical_key(domain))
            return session if session is not None and session.age_seconds < self.max_age else None
        path = self._domain_path(domain)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("key") != _canonical_key(domain):
                return None
            session = CachedSession(
                cookies=data.get("cookies", []),
                user_agent=data.get("user_agent", ""),
                timestamp=data.get("timestamp", 0),
                domain=domain,
            )
            if session.age_seconds < self.max_age:
                logger.debug(
                    "Loaded cached session for %s (age: %.0fs)",
                    domain,
                    session.age_seconds,
                )
                return session
            logger.debug(
                "Cached session for %s expired (age: %.0fs)",
                domain,
                session.age_seconds,
            )
        except (json.JSONDecodeError, OSError, AttributeError, TypeError, ValueError) as e:
            logger.warning("Failed to load session for %s: %s", domain, e)
        return None

    def save(self, domain: str, cookies: list[dict], user_agent: str) -> None:
        if not self.persistent:
            self._memory[_canonical_key(domain)] = CachedSession(
                cookies,
                user_agent,
                time.time(),
                domain,
            )
            return
        path = self._domain_path(domain)
        try:
            data = {
                "key": _canonical_key(domain),
                "cookies": cookies,
                "user_agent": user_agent,
                "timestamp": time.time(),
            }
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            logger.debug("Saved session for %s", domain)
        except OSError as e:
            logger.warning("Failed to save session for %s: %s", domain, e)

    def _domain_path(self, domain: str) -> Path:
        return _cache_path(self._dir, "cf_session", domain)


class RungCache:
    """Per-domain rung cache — remembers which engine won for each domain.

    On a cache hit the router skips the full ladder and calls the winning
    engine directly.  On a cache miss (or a cached engine returning a CF
    block) the full ladder runs as before and the cache is updated with the
    new winner.

    Invalidation policy
    -------------------
    - TTL: 24 hours per entry (campaigns can run for hours; 6h would cause
      redundant solves on multi-day campaigns).
    - No aggressive invalidation on HTTP errors (403/503 from a stale
      clearance is resolved automatically by the adaptive fallback — run the
      full ladder, update the cache with the new winner).
    - Separate directory from SessionCache so the two concerns are isolated.

    Only engines that carry state (cookies + UA) are cached (Tier 1-3).
    Engines 4-6 are stateless/run-once and are never cached.
    """

    # Engines 4-6 are never stored in the rung cache.
    PERSISTENT_ENGINES = frozenset({"curl_cffi_cached", "curl_cffi_fresh", "scrapling"})

    def __init__(
        self,
        cache_dir: str | Path | None = None,
        max_age: int = 24 * 3600,
        *,
        persistent: bool = True,
    ):
        self._dir = Path(cache_dir) if cache_dir is not None else DEFAULT_RUNG_CACHE_DIR
        self.persistent = persistent
        if persistent:
            self._dir.mkdir(parents=True, exist_ok=True)
        self.max_age = max_age
        self._memory: dict[str, RungEntry] = {}

    def load(self, domain: str) -> RungEntry | None:
        """Return the cached rung for *domain* if it is still fresh."""
        domain = _canonical_key(domain)
        if domain in self._memory:
            entry = self._memory[domain]
            if entry.age_seconds < self.max_age:
                logger.debug(
                    "RungCache hit for %s → %s (age: %.0fs)",
                    domain,
                    entry.engine,
                    entry.age_seconds,
                )
                return entry
            logger.debug("RungCache stale for %s (age: %.0fs)", domain, entry.age_seconds)
            del self._memory[domain]

        if not self.persistent:
            return None
        # Persisted entry on disk.
        path = self._domain_path(domain)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("key") != domain:
                return None
            entry = RungEntry(
                engine=data.get("engine", ""),
                cookies=data.get("cookies", []),
                user_agent=data.get("user_agent", ""),
                timestamp=data.get("timestamp", 0),
            )
            if entry.age_seconds < self.max_age:
                logger.debug(
                    "RungCache hit (disk) for %s → %s (age: %.0fs)",
                    domain,
                    entry.engine,
                    entry.age_seconds,
                )
                self._memory[domain] = entry
                return entry
            logger.debug("RungCache stale (disk) for %s (age: %.0fs)", domain, entry.age_seconds)
        except (json.JSONDecodeError, OSError, AttributeError, TypeError, ValueError) as e:
            logger.warning("RungCache failed to load %s: %s", domain, e)
        return None

    def save(self, domain: str, engine: str, cookies: list[dict], user_agent: str) -> None:
        """Persist the winning rung for *domain*.

        Engines 4-6 are stateless and never cached.
        """
        if engine not in self.PERSISTENT_ENGINES:
            logger.debug("RungCache: skipping persist for stateless engine %s", engine)
            return
        domain = _canonical_key(domain)
        if not self.persistent:
            self._memory[domain] = RungEntry(engine, cookies, user_agent, time.time())
            return
        path = self._domain_path(domain)
        try:
            timestamp = time.time()
            data = {
                "key": domain,
                "engine": engine,
                "cookies": cookies,
                "user_agent": user_agent,
                "timestamp": timestamp,
            }
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            self._memory[domain] = RungEntry(
                engine=engine,
                cookies=cookies,
                user_agent=user_agent,
                timestamp=timestamp,
            )
            logger.debug("RungCache saved for %s → %s", domain, engine)
        except OSError as e:
            logger.warning("RungCache failed to save %s: %s", domain, e)

    def evict(self, domain: str) -> None:
        """Remove the cached rung for *domain* (e.g. after a manual clear)."""
        domain = _canonical_key(domain)
        self._memory.pop(domain, None)
        if not self.persistent:
            return
        path = self._domain_path(domain)
        try:
            path.unlink(missing_ok=True)
            logger.debug("RungCache evicted for %s", domain)
        except OSError as e:
            logger.warning("RungCache failed to evict %s: %s", domain, e)

    def _domain_path(self, domain: str) -> Path:
        return _cache_path(self._dir, "rung", domain)


class RobotsCache:
    """Per-host robots.txt rules cache with TTL.

    Fetches and parses robots.txt for a host on first access, then caches
    the parsed result.  Failures are cached as None so we do not re-fetch
    a broken robots.txt on every request.

    TTL matches the SessionCache pattern (default 6 hours).
    """

    # Sentinel stored in memory when a host has no robots.txt or is unreachable.
    _ABSENT = object()

    def __init__(
        self,
        cache_dir: str | Path | None = None,
        max_age: int = 6 * 3600,
    ):
        self._dir = Path(cache_dir) if cache_dir is not None else DEFAULT_ROBOTS_CACHE_DIR
        self._dir.mkdir(parents=True, exist_ok=True)
        self.max_age = max_age
        # In-memory cache: host -> (timestamp, result | _ABSENT | None)
        self._memory: dict[str, tuple[float, object]] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def can_fetch(self, url: str, user_agent: str = "*") -> bool | None:
        """Return True / False if robots.txt is known, or None on failure.

        None means "we couldn't determine" — caller must decide whether to
        allow or block.  This is the fail-open contract.
        """
        try:
            from urllib.parse import urlparse
        except ImportError:
            return None

        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None
        host = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"

        rules = self._load(host)
        if rules is self._ABSENT or rules is None:
            # Could not determine — fail open
            return None

        try:
            # _load yields only parsed Protego rules after the sentinel checks.
            return cast(_RobotsRules, rules).can_fetch(url, user_agent)
        except Exception:
            # Malformed robots.txt — fail open
            return None

    def crawl_delay(self, url: str, user_agent: str = "*") -> float | None:
        """Return the Crawl-delay in seconds for the host, or None if unset.

        Returns a float in (0, inf).  Values < 1 are valid (e.g. 0.5s).
        """
        try:
            from urllib.parse import urlparse
        except ImportError:
            return None

        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None
        host = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"

        rules = self._load(host)
        if rules is self._ABSENT or rules is None:
            return None

        try:
            parsed_rules = cast(_RobotsRules, rules)
            delay_getter = getattr(parsed_rules, "get_crawl_delay", parsed_rules.crawl_delay)
            delay = delay_getter(user_agent)
            # Protego returns None when no Crawl-delay is declared
            if delay is None:
                return None
            return float(delay)
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _load(self, host: str) -> object:
        """Load parsed robots.txt for *host* from memory or disk.

        Returns the Protego Protego instance, _ABSENT, or None on error.
        """
        host = _canonical_key(host)
        now = time.time()

        # Check in-memory cache first
        if host in self._memory:
            ts, val = self._memory[host]
            if now - ts < self.max_age:
                return val
            # Expired — drop and fall through to disk / re-fetch

        # Check disk cache
        path = self._domain_path(host)
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("key") != host:
                    raise ValueError("Robots cache key mismatch")
                ts = data.get("timestamp", 0.0)
                raw_text = data.get("robots_txt", "")
                if now - ts < self.max_age:
                    rules = self._parse(raw_text)
                    self._memory[host] = (ts, rules)
                    return rules
            except (json.JSONDecodeError, OSError, AttributeError, TypeError, ValueError) as e:
                logger.debug("RobotsCache disk load failed for %s: %s", host, e)

        # Re-fetch from the network
        return self._fetch_and_cache(host)

    def _fetch_and_cache(self, host: str) -> object:
        """Fetch robots.txt, parse it, cache it, return the result."""
        host = _canonical_key(host)
        now = time.time()
        try:
            import protego
        except ImportError:
            logger.debug("Protego not installed — RobotsCache unavailable")
            return None

        from urllib.parse import urlparse

        if urlparse(host).scheme not in ("http", "https"):
            return self._ABSENT
        robots_url = f"{host}/robots.txt"
        raw_text = ""
        try:
            import urllib.request

            # Origin scheme is restricted to HTTP(S) above; no file/custom URLs.
            with urllib.request.urlopen(robots_url, timeout=10) as resp:  # nosec B310
                raw_text = resp.read().decode("utf-8", errors="replace")
        except Exception as e:
            logger.debug("RobotsCache could not fetch %s: %s", robots_url, e)
            # Cache the absence so we do not re-fetch repeatedly
            self._memory[host] = (now, self._ABSENT)
            self._persist_absent(host)
            return self._ABSENT

        rules = self._parse(raw_text)
        self._memory[host] = (now, rules)
        self._persist(host, raw_text, rules)
        return rules

    def _parse(self, raw_text: str):
        """Parse robots.txt text into a Protego instance."""
        if not raw_text:
            return self._ABSENT
        try:
            import protego

            return protego.Protego.parse(raw_text)
        except Exception:
            return self._ABSENT

    def _persist(self, host: str, raw_text: str, rules) -> None:
        path = self._domain_path(host)
        try:
            data = {
                "key": _canonical_key(host),
                "timestamp": time.time(),
                "robots_txt": raw_text,
            }
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            logger.debug("RobotsCache saved for %s", host)
        except OSError as e:
            logger.warning("RobotsCache persist failed for %s: %s", host, e)

    def _persist_absent(self, host: str) -> None:
        """Write a sentinel indicating the host has no usable robots.txt."""
        path = self._domain_path(host)
        try:
            data = {
                "key": _canonical_key(host),
                "timestamp": time.time(),
                "robots_txt": "",
            }
            path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass

    def _domain_path(self, host: str) -> Path:
        return _cache_path(self._dir, "robots", host)
