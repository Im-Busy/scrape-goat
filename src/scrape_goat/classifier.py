"""TierClassifier — rule-based tier selector for ScrapeRouter.

Resolves a URL + context dict to a starting tier (1-6) using orthogonal
boolean/integer signals, a Python-dict decision tree, and a fixed priority
order.  The classifier is deterministic and fully offline.

Signal index (20 dimensions):
  1. url_tld          — TLD string (e.g. ".com", ".gov", ".onion")
  2. path_depth       — number of slashes after the domain (int)
  3. has_query        — bool
  4. has_fragment     — bool
  5. is_ip_address    — bool
  6. scheme           — "http" or "https"
  7. domain_length     — len of netloc string (int)
  8. domain_blocked    — bool (internal blocklist)
  9. domain_allowed   — bool (internal allowlist)
 10. ua_hint          — bool (User-Agent present in context)
 11. lang_hint        — bool (Accept-Language present in context)
 12. cookie_present   — bool
 13. num_failed       — len(prior_tiers_failed)
 14. last_failed      — highest tier in prior_tiers_failed, or 0
 15. status_code_hint — HTTP status integer or None
 16. last_reason      — failure reason string or ""
 17. content_type_hint — string or ""
 18. server_hint       — string or ""
 19. robots_restricted — bool
 20. anti_bot_path    — bool (known anti-bot URL patterns)

Classifier priority order (evaluated top-to-bottom):
  1. Prior-failure override: never return a tier in prior_tiers_failed
  2. Malformed URL → raise ValueError (caller falls back to tier 1)
  3. Known blocklist domains → tier 4 (SeleniumBase)
  4. Known allowlist domains → tier 1 (curl_cffi)
  5. Onion / i2p / tor addresses → tier 6 (Byparr)
  6. JS-required failure in history → tier 3 (Scrapling)
  7. 403/503 status hint + no prior failures → tier 2 (curl_cffi fresh)
  8. Anti-bot path pattern detected → tier 2
  9. robots.txt signals restriction → tier 2
 10. IP address URL → tier 2
 11. http (not https) → tier 1
 12. Domain length > 60 → tier 2 (long subdomain chains often indicate anti-bot)
 13. Path depth > 5 → tier 2 (deep paths more likely protected)
 14. Has query + has fragment → tier 2
 15. Known heavy server fingerprints → tier 2
 16. Default → tier 1
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
from typing import TypedDict

from scrape_goat._classifier_smoke import (
    _smoke_all_features_accessible,
    _smoke_antibot_path,
    _smoke_basic_predict,
    _smoke_blocklist_domain,
    _smoke_context_signals,
    _smoke_deep_path,
    _smoke_deterministic,
    _smoke_http_scheme,
    _smoke_import,
    _smoke_instantiate,
    _smoke_ip_address,
    _smoke_js_failure_history,
    _smoke_long_domain,
    _smoke_malformed_url_fallback,
    _smoke_onion_tld,
    _smoke_prior_failures_exclusion,
)

# ---------------------------------------------------------------------------
# Internal reputation lists (extendable without code changes)
# ---------------------------------------------------------------------------

# Domains known to block simple HTTP clients — start at SeleniumBase.
_BLOCKED_DOMAINS: frozenset[str] = frozenset(
    {
        "cloudflare.com",
        "akamai.com",
        "imperva.com",
        "sucuri.net",
        "incapsula.com",
        "ddos-guard.net",
        "fastly.com",
    }
)

# Domains known to be easy — start at curl_cffi.
_ALLOWED_DOMAINS: frozenset[str] = frozenset(
    {
        "example.com",
        "httpbin.org",
        "example.org",
        "httpbin.io",
        "scanme.nmap.org",
        "neverssl.com",
    }
)

# TLDs that require Tor / heavy infrastructure.
_TOR_TLDS: frozenset[str] = frozenset({".onion", ".i2p", ".exit"})

# Known anti-bot URL path patterns.
_ANTI_BOT_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"/login", re.IGNORECASE),
    re.compile(r"/sign[in]?", re.IGNORECASE),
    re.compile(r"/checkout", re.IGNORECASE),
    re.compile(r"/cart", re.IGNORECASE),
    re.compile(r"/account", re.IGNORECASE),
    re.compile(r"/profile", re.IGNORECASE),
    re.compile(r"/settings", re.IGNORECASE),
    re.compile(r"/search", re.IGNORECASE),
    re.compile(r"/api/", re.IGNORECASE),
    re.compile(r"/wp-login", re.IGNORECASE),
    re.compile(r"/admin", re.IGNORECASE),
    re.compile(r"/dashboard", re.IGNORECASE),
    re.compile(r"/auth", re.IGNORECASE),
    re.compile(r"/oauth", re.IGNORECASE),
    re.compile(r"/saml", re.IGNORECASE),
    re.compile(r"/captcha", re.IGNORECASE),
    re.compile(r"/challenge", re.IGNORECASE),
    re.compile(r"/cloudflare", re.IGNORECASE),
    re.compile(r"/cdn-cgi", re.IGNORECASE),
    re.compile(r"/_incapsula", re.IGNORECASE),
]

# Server header fingerprints that suggest heavy anti-bot infra.
_ANTI_BOT_SERVER_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"cloudflare", re.IGNORECASE),
    re.compile(r"akamaighost", re.IGNORECASE),
    re.compile(r"nginx.*bad", re.IGNORECASE),
    re.compile(r"sucuri", re.IGNORECASE),
    re.compile(r"incapsula", re.IGNORECASE),
    re.compile(r"ddos-guard", re.IGNORECASE),
    re.compile(r"imperva", re.IGNORECASE),
]

# Content-Type patterns that suggest JS-rendered content.
_JS_CONTENT_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"text/html.*charset=utf-8", re.IGNORECASE),
    re.compile(r"text/html", re.IGNORECASE),  # HTML may need JS
]

# Known JS-required failure reason strings (partial match).
_JS_FAILURE_HINTS: frozenset[str] = frozenset(
    {
        "js-required",
        "javascript",
        "needs js",
        "requires javascript",
        "cloudflare",
        "turnstile",
        "captcha",
    }
)


# ---------------------------------------------------------------------------
# Feature extractor
# ---------------------------------------------------------------------------


class Signals(TypedDict, total=False):
    """Typed feature values; partial mappings remain valid for custom rules."""

    url_tld: str
    path_depth: int
    has_query: bool
    has_fragment: bool
    is_ip_address: bool
    scheme: str
    domain_length: int
    domain_blocked: bool
    domain_allowed: bool
    ua_hint: bool
    lang_hint: bool
    cookie_present: bool
    num_failed: int
    last_failed: int
    last_reason: str
    status_code_hint: int | None
    content_type_hint: str
    server_hint: str
    robots_restricted: bool
    anti_bot_path: bool


class FeatureExtractor:
    """Extract URL and context signals, including the HTTP status hint.

    Context dict shape:
        status_code_hint  — int | None
        user_agent_hint   — str | None
        accept_language_hint — str | None
        cookie_present    — bool | None
        prior_tiers_failed — list[int] | None
        last_failure_reason — str | None
        content_type_hint — str | None
        server_hint       — str | None
        robots_restricted — bool | None
        domain_known      — bool (unused internally; reserved for future)
    """

    __slots__ = ()

    def extract(self, url: str, context: dict) -> Signals:
        signals: Signals = {}

        # --- URL-level signals ---
        try:
            from urllib.parse import urlparse
        except ImportError:
            # urlparse is stdlib; this branch is unreachable on CPython 3.13
            raise RuntimeError("urlparse unavailable") from None

        # Guard: treat None or non-string URL as malformed
        if not isinstance(url, str) or not url:
            raise ValueError(f"Malformed URL: {url!r}")

        try:
            parsed = urlparse(url)
        except Exception as e:
            raise ValueError(f"Could not parse URL {url!r}: {e}") from e

        netloc = parsed.netloc or ""
        path = parsed.path or ""
        query = parsed.query or ""
        fragment = parsed.fragment or ""
        scheme = parsed.scheme or ""

        # Guard: urlparse accepts strings with no scheme/netloc; reject them.
        if not netloc:
            raise ValueError(f"Malformed URL (no netloc): {url!r}")

        try:
            hostname = parsed.hostname or ""
        except ValueError as e:
            raise ValueError(f"Could not parse URL {url!r}: {e}") from e
        if not hostname:
            raise ValueError(f"Malformed URL (no hostname): {url!r}")

        # 1. TLD
        tld = self._extract_tld(hostname)
        signals["url_tld"] = tld

        # 2. Path depth
        signals["path_depth"] = path.count("/")

        # 3. Has query params
        signals["has_query"] = bool(query)

        # 4. Has fragment
        signals["has_fragment"] = bool(fragment)

        # 5. Is IP address
        signals["is_ip_address"] = self._is_ip_address(hostname)

        # 6. Scheme
        signals["scheme"] = scheme.lower() if scheme else "https"

        # 7. Domain length
        signals["domain_length"] = len(netloc)

        # 8. Domain blocked
        domain_base = hostname.lower()
        signals["domain_blocked"] = any(
            domain_base.endswith("." + bd) or domain_base == bd for bd in _BLOCKED_DOMAINS
        )

        # 9. Domain allowed
        signals["domain_allowed"] = any(
            domain_base.endswith("." + ad) or domain_base == ad for ad in _ALLOWED_DOMAINS
        )

        # --- Context-level signals ---
        # 10. UA hint
        signals["ua_hint"] = bool(context.get("user_agent_hint"))

        # 11. Lang hint
        signals["lang_hint"] = bool(context.get("accept_language_hint"))

        # 12. Cookie present
        signals["cookie_present"] = bool(context.get("cookie_present"))

        # 13. Number of prior tiers failed
        prior_failed = context.get("prior_tiers_failed") or []
        if not isinstance(prior_failed, list):
            prior_failed = []
        signals["num_failed"] = len(prior_failed)

        # 14. Last failed tier (highest)
        signals["last_failed"] = max(
            (int(t) for t in prior_failed if isinstance(t, (int, str)) and str(t).isdigit()),
            default=0,
        )

        # 15. HTTP status hint
        status_hint = context.get("status_code_hint")
        signals["status_code_hint"] = status_hint if isinstance(status_hint, int) else None

        # 16. Last failure reason
        signals["last_reason"] = (context.get("last_failure_reason") or "").lower()

        # 17. Content-Type hint
        signals["content_type_hint"] = (context.get("content_type_hint") or "").lower()

        # 18. Server header hint
        signals["server_hint"] = (context.get("server_hint") or "").lower()

        # 19. Robots restricted
        signals["robots_restricted"] = bool(context.get("robots_restricted"))

        # 20. Anti-bot path
        signals["anti_bot_path"] = any(p.search(path) for p in _ANTI_BOT_PATTERNS)

        return signals

    def _extract_tld(self, netloc: str) -> str:
        """Return the TLD including the leading dot, e.g. '.com', '.co.uk'."""
        try:
            from tld import get_tld
        except ImportError:
            # Fallback: split on last dot
            lowered = netloc.lower()
            if "." in lowered:
                return "." + lowered.rsplit(".", 1)[-1]
            return ""
        try:
            # get_tld("https://www.example.com") → "com"
            res = get_tld(netloc, fix_protocol=True)
            return "." + str(res) if res else ""
        except Exception:
            lowered = netloc.lower()
            if "." in lowered:
                return "." + lowered.rsplit(".", 1)[-1]
            return ""

    def _is_ip_address(self, host: str) -> bool:
        """Return True if the hostname is an IP address (v4 or v6)."""
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False


# ---------------------------------------------------------------------------
# Tier decision tree (Python-dict encoded)
# ---------------------------------------------------------------------------


class TierDecisionTree:
    """Python-dict encoded decision tree mapping signal dicts to tiers.

    Rules are evaluated top-to-bottom.  The first matching rule wins.
    Each rule is a callable(signal_dict) → bool, or a predicate string
    for simple key==value checks.
    """

    def __init__(self, rules: list[tuple[Callable[[Signals], bool], int]] | None = None):
        # Each entry: (predicate_function(signals) -> bool, tier_int)
        self._rules = rules or self._default_rules()

    def _default_rules(self) -> list[tuple[Callable[[Signals], bool], int]]:
        return [
            # Rule 1: Blocked domain → tier 4
            (lambda s: bool(s.get("domain_blocked")), 4),
            # Rule 2: Allowed domain → tier 1
            (lambda s: bool(s.get("domain_allowed")), 1),
            # Rule 3: Onion / i2p / tor TLD → tier 6
            (lambda s: s.get("url_tld", "") in _TOR_TLDS, 6),
            # Rule 4: JS-required failure in history → tier 3
            (
                lambda s: (
                    _contains_any(s.get("last_reason", ""), _JS_FAILURE_HINTS)
                    and s.get("num_failed", 0) > 0
                ),
                3,
            ),
            # Rule 5: 403 / 503 status hint + no prior failures → tier 2
            (
                lambda s: s.get("status_code_hint") in {403, 503} and s.get("num_failed", 0) == 0,
                2,
            ),
            # Rule 6: Anti-bot path detected → tier 2
            (lambda s: bool(s.get("anti_bot_path")), 2),
            # Rule 7: robots.txt signals restriction → tier 2
            (lambda s: bool(s.get("robots_restricted")), 2),
            # Rule 8: IP address URL → tier 2
            (lambda s: bool(s.get("is_ip_address")), 2),
            # Rule 9: http (not https) → tier 1 (no TLS fingerprint needed)
            (lambda s: s.get("scheme") == "http", 1),
            # Rule 10: Domain length > 60 → tier 2
            (lambda s: s.get("domain_length", 0) > 60, 2),
            # Rule 11: Path depth > 5 → tier 2
            (lambda s: s.get("path_depth", 0) > 5, 2),
            # Rule 12: Has query + fragment simultaneously → tier 2
            (lambda s: bool(s.get("has_query")) and bool(s.get("has_fragment")), 2),
            # Rule 13: Known anti-bot server header → tier 2
            (
                lambda s: _matches_any(s.get("server_hint", ""), _ANTI_BOT_SERVER_PATTERNS),
                2,
            ),
            # Default: tier 1
            (lambda s: True, 1),
        ]

    def resolve(self, signals: Signals) -> int:
        """Evaluate rules top-to-bottom; return the first matching tier."""
        for predicate, tier in self._rules:
            if predicate(signals):
                return tier
        return 1


# ---------------------------------------------------------------------------
# Helper utilities
# ---------------------------------------------------------------------------


def _contains_any(text: str, needles: frozenset[str]) -> bool:
    return any(needle in text for needle in needles)


def _matches_any(text: str, patterns: list[re.Pattern[str]]) -> bool:
    return any(p.search(text) for p in patterns)


# ---------------------------------------------------------------------------
# TierClassifier
# ---------------------------------------------------------------------------


class NoAvailableTierError(ValueError):
    """No unfailed tier remains at or above the recommended starting tier."""

    def __init__(self, failed_tiers: set[int]) -> None:
        self.failed_tiers = tuple(sorted(failed_tiers))
        super().__init__(
            "No available tier remains; failed methods are deferred: "
            "test again if necessary in the future"
        )


class TierClassifier:
    """Rule-based tier selector for ScrapeRouter.

    Usage:
        classifier = TierClassifier()
        tier = classifier.predict("https://example.com/login", {
            "prior_tiers_failed": [],
            "user_agent_hint": "curl/7.0",
        })
        # tier is an int 1-6

    The classifier is deterministic and offline — no network calls during
    predict().  It raises ValueError on a malformed URL; the caller must
    catch this and fall back to tier 1.
    """

    def __init__(self) -> None:
        self._extractor = FeatureExtractor()
        self._tree = TierDecisionTree()

    def predict(self, url: str, context: dict) -> int:
        """Return the recommended starting tier (1-6) for *url*.

        Args:
            url: The target URL string.
            context: Dict of additional signals.  Supported keys:
                - status_code_hint: int | None
                - user_agent_hint: str | None
                - accept_language_hint: str | None
                - cookie_present: bool | None
                - prior_tiers_failed: list[int] | None
                - last_failure_reason: str | None
                - content_type_hint: str | None
                - server_hint: str | None
                - robots_restricted: bool | None
                - domain_known: bool | None

        Returns:
            int 1-6 representing the recommended starting tier.

        Raises:
            ValueError: if the URL cannot be parsed.
            NoAvailableTierError: if no compatible unfailed tier remains.
        """
        # Extract signals
        signals = self._extractor.extract(url, context)

        # Resolve to a tier
        raw_tier = self._tree.resolve(signals)

        # Enforce prior-tiers-failed constraint: never return a tier already failed.
        prior_failed = context.get("prior_tiers_failed") or []
        if not isinstance(prior_failed, list):
            prior_failed = []
        failed_set = {int(t) for t in prior_failed if _is_int_like(t)}

        if raw_tier in failed_set:
            # Bump up to the next available tier above the highest failed.
            next_tier = max(failed_set, default=0) + 1
            if next_tier <= 6:
                return next_tier
            for tier in range(raw_tier + 1, 7):
                if tier not in failed_set:
                    return tier
            raise NoAvailableTierError(failed_set)

        return raw_tier


def _is_int_like(value: object) -> bool:
    return isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit())


# ---------------------------------------------------------------------------
# Smoke tests — run with:  python -m scrape_goat.classifier
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    print("Running TierClassifier smoke tests...\n")
    _smoke_import()
    _smoke_instantiate()
    _smoke_basic_predict()
    _smoke_deterministic()
    _smoke_prior_failures_exclusion()
    _smoke_blocklist_domain()
    _smoke_onion_tld()
    _smoke_antibot_path()
    _smoke_malformed_url_fallback()
    _smoke_deep_path()
    _smoke_long_domain()
    _smoke_ip_address()
    _smoke_http_scheme()
    _smoke_context_signals()
    _smoke_js_failure_history()
    _smoke_all_features_accessible()
    print("\nAll TierClassifier smoke tests PASSED.")
