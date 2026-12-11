"""Private functions for the classifier module smoke entry point."""

from __future__ import annotations


def _smoke_import() -> None:
    """TC-1: classifier module imports without error."""
    from scrape_goat.classifier import (
        FeatureExtractor,
        TierClassifier,
        TierDecisionTree,
    )

    assert TierClassifier is not None
    assert FeatureExtractor is not None
    assert TierDecisionTree is not None
    print("[PASS] TC-1 import — TierClassifier, FeatureExtractor, TierDecisionTree all importable")


def _smoke_instantiate() -> None:
    """TC-2: TierClassifier() instantiates with no args."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    assert c is not None
    print("[PASS] TC-2 instantiate — TierClassifier() with no args")


def _smoke_basic_predict() -> None:
    """TC-3: predict returns an int in 1-6 for a simple URL."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    tier = c.predict("https://example.com", {})
    assert isinstance(tier, int), f"Expected int, got {type(tier)}"
    assert 1 <= tier <= 6, f"Expected tier 1-6, got {tier}"
    print(f"[PASS] TC-3 basic-predict — predict('https://example.com', {{}}) = {tier}")


def _smoke_deterministic() -> None:
    """TC-4: Same input always returns the same output."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    url = "https://example.com/login?foo=bar"
    results = [c.predict(url, {"prior_tiers_failed": []}) for _ in range(10)]
    assert len(set(results)) == 1, f"Non-deterministic: {results}"
    print(f"[PASS] TC-4 deterministic — 10 calls returned {results[0]} consistently")


def _smoke_prior_failures_exclusion() -> None:
    """TC-5: prior_tiers_failed prevents returning those tiers."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()

    # example.com is allowlisted → tier 1
    base_tier = c.predict("https://example.com", {})
    assert base_tier == 1, f"Expected tier 1 (allowlist), got {base_tier}"

    # If tier 1 is in failed list, classifier must NOT return 1
    context = {"prior_tiers_failed": [1]}
    tier = c.predict("https://example.com", context)
    assert tier != 1, f"Must not return failed tier 1; got {tier}"
    assert 2 <= tier <= 6, f"Expected tier 2-6 after excluding failed, got {tier}"
    print(f"[PASS] TC-5 prior-failures-exclusion — base={base_tier}, after fail [1]={tier} (not 1)")

    # Tier 1 and 2 both failed → must return >= 3
    context2 = {"prior_tiers_failed": [1, 2]}
    tier2 = c.predict("https://example.com", context2)
    assert tier2 not in (1, 2), f"Must not return failed tiers 1 or 2; got {tier2}"
    assert 3 <= tier2 <= 6, f"Expected tier 3-6, got {tier2}"
    print(f"       after fail [1,2]={tier2} (not 1 or 2)")

    # All tiers 1-5 failed → must return 6
    context3 = {"prior_tiers_failed": [1, 2, 3, 4, 5]}
    tier3 = c.predict("https://example.com", context3)
    assert tier3 == 6, f"Expected tier 6 when 1-5 failed, got {tier3}"
    print(f"       after fail [1-5]={tier3} (exactly 6)")


def _smoke_blocklist_domain() -> None:
    """TC-6: Blocked domain returns tier 4 (SeleniumBase)."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    # A domain ending in cloudflare.com should route to tier 4
    tier = c.predict("https://www.cloudflare.com/cdn-cgi/trace", {})
    assert tier == 4, f"Expected tier 4 for blocked domain, got {tier}"
    print(f"[PASS] TC-6 blocklist-domain — cloudflare.com -> tier {tier}")


def _smoke_onion_tld() -> None:
    """TC-7: Onion TLD returns tier 6 (Byparr)."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    tier = c.predict("http://example.onion/some/path", {})
    assert tier == 6, f"Expected tier 6 for .onion TLD, got {tier}"
    print(f"[PASS] TC-7 onion-tld — .onion -> tier {tier}")


def _smoke_antibot_path() -> None:
    """TC-8: Login/checkout path returns tier 2 (for non-allowlisted domain)."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    # Use a domain not in the allowlist so the /login rule fires.
    tier = c.predict("https://some-random-site.test/login?next=/dashboard", {})
    assert tier == 2, f"Expected tier 2 for /login path, got {tier}"
    print(f"[PASS] TC-8 antibot-path — /login (some-random-site.test) -> tier {tier}")


def _smoke_malformed_url_fallback() -> None:
    """TC-9: Malformed URL raises ValueError (caller falls back to tier 1)."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    try:
        c.predict("not a url at all", {})
        assert False, "Expected ValueError for malformed URL"
    except ValueError:
        pass
    print("[PASS] TC-9 malformed-url — raises ValueError (caller fallback to tier 1)")


def _smoke_deep_path() -> None:
    """TC-10: Path depth > 5 returns tier 2 (non-allowlisted domain)."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    deep_url = "https://some-random-site.test/a/b/c/d/e/f/g"
    tier = c.predict(deep_url, {})
    assert tier == 2, f"Expected tier 2 for deep path, got {tier}"
    print(f"[PASS] TC-10 deep-path — depth=6 -> tier {tier}")


def _smoke_long_domain() -> None:
    """TC-11: Domain length > 60 returns tier 2 (non-allowlisted domain)."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    # Domain not in allowlist; long domain rule fires.
    long_domain = "https://" + "a" * 50 + ".some-random-site.test/"
    tier = c.predict(long_domain, {})
    assert tier == 2, f"Expected tier 2 for long domain, got {tier}"
    print(f"[PASS] TC-11 long-domain — len(netloc)=64 -> tier {tier}")


def _smoke_ip_address() -> None:
    """TC-12: IP address URL returns tier 2."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    tier = c.predict("http://1.2.3.4/some/path", {})
    assert tier == 2, f"Expected tier 2 for IP address URL, got {tier}"
    print(f"[PASS] TC-12 ip-address — http://1.2.3.4 -> tier {tier}")


def _smoke_http_scheme() -> None:
    """TC-13: http:// URL returns tier 1."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()
    tier = c.predict("http://example.com/", {})
    assert tier == 1, f"Expected tier 1 for http://, got {tier}"
    print(f"[PASS] TC-13 http-scheme — http://example.com -> tier {tier}")


def _smoke_context_signals() -> None:
    """TC-14: Context signals (robots_restricted, server_hint) affect tier."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()

    # Without robots_restricted → tier 1 (non-allowlisted domain)
    base = c.predict("https://some-random-site.test/", {})
    assert base == 1, f"Expected tier 1 for unknown domain, got {base}"

    # With robots_restricted=True → tier 2
    tier_r = c.predict("https://some-random-site.test/", {"robots_restricted": True})
    assert tier_r == 2, f"Expected tier 2 with robots_restricted=True, got {tier_r}"
    print(f"[PASS] TC-14 context-signals — base={base}, robots_restricted=True -> tier {tier_r}")

    # With anti-bot server hint → tier 2
    tier_s = c.predict("https://some-random-site.test/", {"server_hint": "cloudflare"})
    assert tier_s == 2, f"Expected tier 2 with server_hint='cloudflare', got {tier_s}"
    print(f"       server_hint='cloudflare' -> tier {tier_s}")


def _smoke_js_failure_history() -> None:
    """TC-15: last_failure_reason containing 'js-required' escalates to tier 3."""
    from scrape_goat.classifier import TierClassifier

    c = TierClassifier()

    # Without failure history → tier 1 (non-allowlisted domain)
    base = c.predict("https://some-random-site.test/some/path", {})

    # With JS-required failure history → tier 3
    tier = c.predict(
        "https://some-random-site.test/some/path",
        {
            "prior_tiers_failed": [1],
            "last_failure_reason": "js-required: cloudflare turnstile detected",
        },
    )
    assert tier == 3, f"Expected tier 3 after JS failure, got {tier}"
    print(
        f"[PASS] TC-15 js-failure-history — base={base}, after js-required failure -> tier {tier}"
    )


def _smoke_all_features_accessible() -> None:
    """TC-16: All 19 signals are accessible from FeatureExtractor."""
    from scrape_goat.classifier import FeatureExtractor

    ext = FeatureExtractor()
    signals = ext.extract(
        "https://www.some-random-site.test:8080/path/to/page?q=1#frag",
        {
            "status_code_hint": 403,
            "user_agent_hint": "curl/7.0",
            "accept_language_hint": "en-US",
            "cookie_present": True,
            "prior_tiers_failed": [1, 2],
            "last_failure_reason": "timeout",
            "content_type_hint": "text/html",
            "server_hint": "nginx",
            "robots_restricted": True,
            "domain_known": True,
        },
    )

    expected_keys = {
        "url_tld",
        "path_depth",
        "has_query",
        "has_fragment",
        "is_ip_address",
        "scheme",
        "domain_length",
        "domain_blocked",
        "domain_allowed",
        "ua_hint",
        "lang_hint",
        "cookie_present",
        "num_failed",
        "last_failed",
        "last_reason",
        "content_type_hint",
        "server_hint",
        "robots_restricted",
        "anti_bot_path",
    }
    assert expected_keys.issubset(signals.keys()), (
        f"Missing signals: {expected_keys - set(signals.keys())}"
    )
    # Spot-check a few
    assert signals["path_depth"] == 3, f"Expected path_depth=3, got {signals['path_depth']}"
    assert signals["has_query"] is True
    assert signals["has_fragment"] is True
    assert signals["num_failed"] == 2
    assert signals["last_failed"] == 2
    assert signals["ua_hint"] is True
    print("[PASS] TC-16 all-19-signals — all signals extracted and accessible")
