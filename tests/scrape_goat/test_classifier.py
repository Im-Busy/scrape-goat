"""Synthetic offline regressions for the documented classifier contracts."""

from __future__ import annotations

import copy
import sys
import types

import pytest

from scrape_goat.classifier import (
    _ALLOWED_DOMAINS,
    _BLOCKED_DOMAINS,
    FeatureExtractor,
    TierClassifier,
    TierDecisionTree,
)

UNKNOWN = "https://ordinary.test/"


def test_classifier_resolves_patched_signal_collections(monkeypatch) -> None:
    import re

    import scrape_goat.classifier as classifier

    monkeypatch.setattr(classifier, "_BLOCKED_DOMAINS", frozenset({"blocked.test"}))
    monkeypatch.setattr(classifier, "_ALLOWED_DOMAINS", frozenset({"allowed.test"}))
    monkeypatch.setattr(classifier, "_ANTI_BOT_PATTERNS", [re.compile(r"/custom")])

    assert classifier.TierClassifier().predict("https://blocked.test/", {}) == 4
    assert classifier.TierClassifier().predict("https://allowed.test/custom", {}) == 1
    assert classifier.TierClassifier().predict("https://ordinary.test/custom", {}) == 2


def test_classifier_smoke_uses_current_public_class(monkeypatch, capsys) -> None:
    import scrape_goat.classifier as classifier

    calls = []

    def predict(_self, url, context):
        calls.append((url, context))
        return 2

    monkeypatch.setattr(classifier.TierClassifier, "predict", predict)
    classifier._smoke_basic_predict()

    assert calls == [("https://example.com", {})]
    assert "[PASS] TC-3 basic-predict" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("url", "context", "expected"),
    [
        (UNKNOWN, {}, 1),
        ("http://ordinary.test/", {}, 1),
        (UNKNOWN, {"content_type_hint": "text/html"}, 1),
        (UNKNOWN, {"content_type_hint": "TEXT/HTML; charset=UTF-8"}, 1),
        (UNKNOWN, {"status_code_hint": 403}, 2),
        (UNKNOWN, {"status_code_hint": 503}, 2),
        (UNKNOWN, {"status_code_hint": 200, "content_type_hint": "text/html"}, 1),
        (UNKNOWN, {"status_code_hint": 404, "content_type_hint": "text/html"}, 1),
        (UNKNOWN, {"status_code_hint": None}, 1),
        (UNKNOWN, {"status_code_hint": 403, "prior_tiers_failed": [5]}, 1),
        ("https://ordinary.test/login", {}, 2),
        ("https://ordinary.test/api/items", {}, 2),
        ("https://ordinary.test/CHECKOUT", {}, 2),
        (UNKNOWN, {"robots_restricted": True}, 2),
        (UNKNOWN, {"server_hint": "CLOUDFLARE"}, 2),
        (UNKNOWN, {"server_hint": "AkamaiGHost"}, 2),
        (UNKNOWN, {"server_hint": "ordinary nginx"}, 1),
        ("https://ordinary.test/a/b/c/d/e", {}, 1),
        ("https://ordinary.test/a/b/c/d/e/f", {}, 2),
        ("https://ordinary.test/?q=1", {}, 1),
        ("https://ordinary.test/#fragment", {}, 1),
        ("https://ordinary.test/?q=1#fragment", {}, 2),
        ("http://ordinary.test/a/b/c/d/e/f?q=1#fragment", {}, 1),
        ("http://ordinary.test/login", {}, 2),
        (UNKNOWN, {"prior_tiers_failed": [1], "last_failure_reason": "JS-REQUIRED"}, 3),
        (UNKNOWN, {"last_failure_reason": "js-required"}, 1),
        (UNKNOWN, {"user_agent_hint": "curl/7", "accept_language_hint": "en"}, 1),
        (UNKNOWN, {"cookie_present": True, "domain_known": True}, 1),
    ],
)
def test_documented_default_rules(url: str, context: dict, expected: int) -> None:
    classifier = TierClassifier()
    before = copy.deepcopy(context)
    results = [classifier.predict(url, context) for _ in range(3)]
    assert results == [expected] * 3
    assert all(type(tier) is int and 1 <= tier <= 6 for tier in results)
    assert context == before


@pytest.mark.parametrize("domain", sorted(_BLOCKED_DOMAINS))
@pytest.mark.parametrize("history", [False, True])
def test_blocklist_has_documented_priority(domain: str, history: bool) -> None:
    context = {
        "robots_restricted": True,
        "status_code_hint": 403,
        "prior_tiers_failed": [1] if history else [],
        "last_failure_reason": "javascript required",
    }
    assert TierClassifier().predict(f"https://child.{domain}/login", context) == 4


@pytest.mark.parametrize("domain", sorted(_ALLOWED_DOMAINS))
def test_allowlist_precedes_history_and_other_signals(domain: str) -> None:
    context = {
        "prior_tiers_failed": [2],
        "last_failure_reason": "js-required",
        "status_code_hint": 503,
        "robots_restricted": True,
    }
    assert TierClassifier().predict(f"https://{domain}/login?a=1#fragment", context) == 1


@pytest.mark.parametrize("suffix", ["onion", "i2p", "exit"])
@pytest.mark.parametrize("authority", ["hidden.{suffix}", "hidden.{suffix}:8080"])
@pytest.mark.parametrize("history", [False, True])
def test_tor_precedes_js_history_and_retains_tld_with_port(
    suffix: str, authority: str, history: bool
) -> None:
    context = {
        "prior_tiers_failed": [1] if history else [],
        "last_failure_reason": "needs js",
    }
    url = "http://" + authority.format(suffix=suffix) + "/login"
    assert FeatureExtractor().extract(url, context)["url_tld"] == "." + suffix
    assert TierClassifier().predict(url, context) == 6


@pytest.mark.parametrize(
    ("authority", "expected"),
    [
        ("example.com:8080", 1),
        ("name:synthetic@example.com:8080", 1),
        ("name:synthetic@www.cloudflare.com:8080", 4),
        ("name:synthetic@hidden.onion:8080", 6),
        ("CLOUDFLARE.COM", 4),
        ("cloudflare.com.ordinary.test", 2),
        ("notcloudflare.com", 2),
    ],
)
def test_reputation_uses_hostname_not_credentials(authority: str, expected: int) -> None:
    assert TierClassifier().predict("https://" + authority + "/login", {}) == expected


@pytest.mark.parametrize(
    "authority",
    [
        "192.0.2.1",
        "192.0.2.1:8080",
        "[2001:db8::1]",
        "[2001:db8::1]:8080",
        "[::1]",
        "name:synthetic@[2001:db8::1]:8080",
    ],
)
def test_ipv4_and_ipv6_signals(authority: str) -> None:
    url = "http://" + authority + "/"
    assert FeatureExtractor().extract(url, {})["is_ip_address"] is True
    assert TierClassifier().predict(url, {}) == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://ordinary.test/page?next=/login",
        "https://ordinary.test/page#/challenge",
        "https://ordinary.test/name?ref=/api/data",
        "https://ordinary.test/page?next=/checkout",
        "https://name:synthetic@ordinary.test/page?next=/admin",
    ],
)
def test_antibot_path_does_not_scan_query_or_fragment(url: str) -> None:
    assert FeatureExtractor().extract(url, {})["anti_bot_path"] is False
    assert TierClassifier().predict(url, {}) == 1


@pytest.mark.parametrize("length", [60, 61])
def test_existing_domain_length_boundary(length: int) -> None:
    domain = "a" * (length - len(".test")) + ".test"
    url = f"https://{domain}/"
    assert FeatureExtractor().extract(url, {})["domain_length"] == length
    assert TierClassifier().predict(url, {}) == (2 if length > 60 else 1)


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        17,
        "not a url",
        "/relative/path",
        "https:///missing-host",
        "https://[invalid]/",
        "https://:8080/",
        "https://name:synthetic@/",
    ],
)
def test_malformed_url_raises_value_error(url: object) -> None:
    with pytest.raises(ValueError):
        TierClassifier().predict(url, {})


@pytest.mark.parametrize(
    ("url", "history", "reason", "expected"),
    [
        (UNKNOWN, [1], "", 2),
        (UNKNOWN, [1, 2], "", 3),
        (UNKNOWN, [1, 2, 3, 4, 5], "", 6),
        (UNKNOWN, [2, 3], "", 1),
        ("https://cloudflare.com/", [4], "", 5),
        ("https://cloudflare.com/", [1, 4, 5], "", 6),
        (UNKNOWN, [1], "requires javascript", 3),
        (UNKNOWN, [1, 3], "captcha", 4),
        ("https://example.com/", [1, 2], "js-required", 3),
    ],
)
def test_prior_failure_exclusion_when_higher_tier_is_available(
    url: str, history: list[int], reason: str, expected: int
) -> None:
    context = {"prior_tiers_failed": history, "last_failure_reason": reason}
    assert TierClassifier().predict(url, context) == expected
    assert expected not in history


@pytest.mark.parametrize(
    ("url", "history"),
    [
        (UNKNOWN, [1, 2, 3, 4, 5, 6]),
        (UNKNOWN, [1, 6]),
        ("http://hidden.onion/", [6]),
    ],
)
def test_failed_tiers_are_deferred_not_recommended(url: str, history: list[int]) -> None:
    if url == UNKNOWN and history == [1, 6]:
        assert TierClassifier().predict(url, {"prior_tiers_failed": history}) == 2
    else:
        with pytest.raises(ValueError) as caught:
            TierClassifier().predict(url, {"prior_tiers_failed": history})
        assert type(caught.value).__name__ == "NoAvailableTierError"
        assert caught.value.failed_tiers == tuple(history)
        assert "test again if necessary in the future" in str(caught.value).lower()


@pytest.mark.parametrize("mask", range(64))
@pytest.mark.parametrize(
    "url",
    [
        UNKNOWN,
        "https://ordinary.test/login",
        "https://cloudflare.com/",
        "http://hidden.onion/",
    ],
)
def test_every_valid_failure_subset_excludes_failed_recommendations(mask: int, url: str) -> None:
    failed = [tier for tier in range(1, 7) if mask & (1 << (tier - 1))]
    try:
        tier = TierClassifier().predict(url, {"prior_tiers_failed": failed})
    except ValueError as error:
        assert type(error).__name__ == "NoAvailableTierError"
        assert failed
    else:
        assert type(tier) is int and 1 <= tier <= 6 and tier not in failed


@pytest.mark.parametrize("history", [None, (), "1", [1, 2]])
def test_existing_history_defaults_and_list_signals(history: object) -> None:
    context = {"prior_tiers_failed": history}
    signals = FeatureExtractor().extract(UNKNOWN, context)
    assert signals["num_failed"] == (2 if isinstance(history, list) else 0)
    assert signals["last_failed"] == (2 if isinstance(history, list) else 0)


def test_all_documented_signals_and_optional_context_defaults() -> None:
    signals = FeatureExtractor().extract(
        "https://ordinary.test/a/b?q=1#part",
        {
            "user_agent_hint": "curl",
            "accept_language_hint": "en",
            "cookie_present": True,
            "prior_tiers_failed": [2, 1],
            "last_failure_reason": "TIMEOUT",
            "content_type_hint": "APPLICATION/JSON",
            "server_hint": "NGINX",
            "robots_restricted": True,
        },
    )
    expected = {
        "url_tld": ".test",
        "path_depth": 2,
        "has_query": True,
        "has_fragment": True,
        "is_ip_address": False,
        "scheme": "https",
        "domain_length": len("ordinary.test"),
        "domain_blocked": False,
        "domain_allowed": False,
        "ua_hint": True,
        "lang_hint": True,
        "cookie_present": True,
        "num_failed": 2,
        "last_failed": 2,
        "last_reason": "timeout",
        "content_type_hint": "application/json",
        "server_hint": "nginx",
        "robots_restricted": True,
        "anti_bot_path": False,
    }
    assert {key: signals[key] for key in expected} == expected
    defaults = FeatureExtractor().extract(
        UNKNOWN,
        {
            "user_agent_hint": None,
            "accept_language_hint": None,
            "cookie_present": None,
            "prior_tiers_failed": None,
            "last_failure_reason": None,
            "content_type_hint": None,
            "server_hint": None,
            "robots_restricted": None,
        },
    )
    for key in ("ua_hint", "lang_hint", "cookie_present", "robots_restricted"):
        assert defaults[key] is False
    for key in ("last_reason", "content_type_hint", "server_hint"):
        assert defaults[key] == ""


def test_custom_tree_first_match_and_no_match_default() -> None:
    assert TierDecisionTree([(lambda s: True, 5), (lambda s: True, 2)]).resolve({}) == 5
    assert TierDecisionTree([(lambda s: False, 4)]).resolve({}) == 1


@pytest.mark.parametrize("outcome", ["com", None, ValueError("synthetic TLD failure")])
def test_optional_tld_success_empty_and_error_paths(monkeypatch, outcome: object) -> None:
    stub = types.ModuleType("tld")
    calls = []

    def get_tld(host: str, *, fix_protocol: bool) -> object:
        calls.append((host, fix_protocol))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    stub.get_tld = get_tld
    monkeypatch.setitem(sys.modules, "tld", stub)
    signals = FeatureExtractor().extract("https://ordinary.com/", {})
    assert signals["url_tld"] == (".com" if outcome else "")
    assert calls == [("ordinary.com", True)]
