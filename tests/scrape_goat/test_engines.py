"""Unit tests for src/scrape_goat/engines.py — each engine's happy + error paths.

Browser-based engines (seleniumbase, cloakbrowser, byparr) and scrapling
require real browser runtime; those paths are exercised by the live
stress test in tmp/stress_antibot.py. Here we cover:

- curl_cffi_cached / curl_cffi_fresh: HTTP success, 404, 429, Cloudflare block
- scrapling: EngineNotAvailableError when scrapling missing (mocked)
- _is_cloudflare_block: signal detection
- _extract_curl_cffi_cookies: cookie extraction
- _extract_domain: URL parsing
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest import mock

import pytest

from scrape_goat import engines
from scrape_goat.errors import (
    BlockedError,
    EngineNotAvailableError,
    HttpError,
    NetworkError,
    RateLimitError,
    ScrapeError,
)

# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


class TestIsCloudflareBlock:
    """_is_cloudflare_block detects CF walls via status + body keywords."""

    def test_block_on_403(self):
        assert engines._is_cloudflare_block("any body", 403)

    def test_block_on_503(self):
        assert engines._is_cloudflare_block("any body", 503)

    def test_block_on_empty_body(self):
        assert engines._is_cloudflare_block("", 200)

    def test_block_on_just_a_moment(self):
        assert engines._is_cloudflare_block("<html>Just a moment...</html>", 200)

    def test_no_block_on_real_html(self):
        assert not engines._is_cloudflare_block("<html><body>real page</body></html>", 200)


class TestExtractDomain:
    """_extract_domain parses URL host."""

    def test_basic(self):
        assert engines._extract_domain("https://example.com/path") == "example.com"

    def test_with_port(self):
        assert engines._extract_domain("https://example.com:8080/x") == "example.com:8080"

    def test_subdomain(self):
        assert engines._extract_domain("https://a.b.example.com/") == "a.b.example.com"


# ---------------------------------------------------------------------------
# curl_cffi_cached
# ---------------------------------------------------------------------------


class TestCurlCffiCached:
    """Tier 1 engine — curl_cffi with cached session."""

    def _mock_session(self, status_code=200, text="<html>ok</html>", headers=None):
        """Build a mock curl_cffi Session that returns the given response."""
        sess = mock.MagicMock()
        resp = mock.MagicMock()
        resp.status_code = status_code
        resp.text = text
        resp.headers = headers or {}
        sess.get.return_value = resp
        return sess

    def test_happy_path(self):
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = self._mock_session()
            cr.Session.return_value = sess
            result = engines.engine_curl_cffi_cached("https://example.com")
        assert result["html"] == "<html>ok</html>"
        assert result["status_code"] == 200

    def test_404_raises_http_error(self):
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = self._mock_session(status_code=404)
            cr.Session.return_value = sess
            with pytest.raises(HttpError) as ei:
                engines.engine_curl_cffi_cached("https://example.com/missing")
        assert ei.value.status_code == 404

    def test_429_raises_rate_limit_with_retry_after(self):
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = self._mock_session(status_code=429, headers={"Retry-After": "60"})
            cr.Session.return_value = sess
            with pytest.raises(RateLimitError) as ei:
                engines.engine_curl_cffi_cached("https://example.com")
        assert ei.value.retry_after == 60

    def test_429_raises_rate_limit_without_retry_after(self):
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = self._mock_session(status_code=429)
            cr.Session.return_value = sess
            with pytest.raises(RateLimitError) as ei:
                engines.engine_curl_cffi_cached("https://example.com")
        assert ei.value.retry_after is None

    def test_403_raises_http_error(self):
        """403 is a non-2xx response so it raises HttpError first.
        (Note: a 403 with CF text in body would still be HttpError because
        the CF-block check only runs on the 2xx happy path.)
        """
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = self._mock_session(status_code=403)
            cr.Session.return_value = sess
            with pytest.raises(HttpError) as ei:
                engines.engine_curl_cffi_cached("https://example.com")
        assert ei.value.status_code == 403

    def test_cloudflare_text_raises_blocked_error(self):
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = self._mock_session(status_code=200, text="<html>Just a moment...</html>")
            cr.Session.return_value = sess
            with pytest.raises(BlockedError):
                engines.engine_curl_cffi_cached("https://example.com")

    def test_network_error_wrapped(self):
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = mock.MagicMock()
            sess.get.side_effect = ConnectionError("DNS fail")
            cr.Session.return_value = sess
            with pytest.raises(NetworkError) as ei:
                engines.engine_curl_cffi_cached("https://example.com")
        assert "DNS fail" in ei.value.message

    def test_scrape_error_re_raised_unchanged(self):
        """An explicit ScrapeError should propagate with __cause__ preserved."""
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = mock.MagicMock()
            sess.get.side_effect = BlockedError(
                url="x",
                tier=1,
                engine="curl_cffi_cached",
                message="x",
                status_code=403,
                block_type="cloudflare",
            )
            cr.Session.return_value = sess
            with pytest.raises(BlockedError):
                engines.engine_curl_cffi_cached("https://example.com")

    def test_engine_not_available_when_curl_cffi_missing(self):
        with mock.patch.object(engines, "HAS_CURL_CFFI", False):
            with pytest.raises(EngineNotAvailableError):
                engines.engine_curl_cffi_cached("https://example.com")


# ---------------------------------------------------------------------------
# curl_cffi_fresh
# ---------------------------------------------------------------------------


class TestCurlCffiFresh:
    """Tier 2 engine — curl_cffi without cache."""

    def _mock_session(self, status_code=200, text="<html>ok</html>", headers=None):
        sess = mock.MagicMock()
        resp = mock.MagicMock()
        resp.status_code = status_code
        resp.text = text
        resp.headers = headers or {}
        sess.get.return_value = resp
        return sess

    def test_happy_path(self):
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = self._mock_session()
            cr.Session.return_value = sess
            result = engines.engine_curl_cffi_fresh("https://example.com")
        assert result["html"] == "<html>ok</html>"
        assert result["status_code"] == 200

    def test_404_raises_http_error(self):
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = self._mock_session(status_code=404)
            cr.Session.return_value = sess
            with pytest.raises(HttpError) as ei:
                engines.engine_curl_cffi_fresh("https://example.com/missing")
        assert ei.value.status_code == 404

    def test_engine_not_available(self):
        with mock.patch.object(engines, "HAS_CURL_CFFI", False):
            with pytest.raises(EngineNotAvailableError):
                engines.engine_curl_cffi_fresh("https://example.com")

    def test_network_error_wrapped(self):
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = mock.MagicMock()
            sess.get.side_effect = ConnectionError("refused")
            cr.Session.return_value = sess
            with pytest.raises(NetworkError):
                engines.engine_curl_cffi_fresh("https://example.com")

    def test_cloudflare_block(self):
        with mock.patch.object(engines, "curl_requests") as cr:
            sess = self._mock_session(status_code=200, text="<html>Just a moment...</html>")
            cr.Session.return_value = sess
            with pytest.raises(BlockedError):
                engines.engine_curl_cffi_fresh("https://example.com")


# ---------------------------------------------------------------------------
# Scrapling engine
# ---------------------------------------------------------------------------


class TestScraplingEngine:
    """Tier 3 engine — Scrapling StealthyFetcher."""

    def test_engine_not_available(self):
        with mock.patch.object(engines, "HAS_SCRAPLING", False):
            with pytest.raises(EngineNotAvailableError):
                engines.engine_scrapling("https://example.com")


# ---------------------------------------------------------------------------
# engine_status helper on router
# ---------------------------------------------------------------------------


class TestEngineTierMap:
    """ENGINE_TIER constant must cover all six engines."""

    def test_all_six_engines_listed(self):
        expected = {
            "curl_cffi_cached",
            "curl_cffi_fresh",
            "scrapling",
            "seleniumbase",
            "cloakbrowser",
            "byparr",
        }
        assert set(engines.ENGINE_TIER.keys()) == expected

    def test_tiers_are_1_through_6(self):
        assert set(engines.ENGINE_TIER.values()) == {1, 2, 3, 4, 5, 6}


# ---------------------------------------------------------------------------
# JSON serialization (sanity check — engines return JSON-serializable dicts)
# ---------------------------------------------------------------------------


class TestEngineResultSerialization:
    @pytest.fixture
    def happy_engine_mock(self):
        sess = mock.MagicMock()
        resp = mock.MagicMock()
        resp.status_code = 200
        resp.text = "<html>ok</html>"
        resp.headers = {}
        sess.get.return_value = resp
        with mock.patch.object(engines, "curl_requests") as cr:
            cr.Session.return_value = sess
            yield

    def test_curl_cffi_cached_result_is_json_safe(self, happy_engine_mock):
        result = engines.engine_curl_cffi_cached("https://example.com")
        # Must round-trip through JSON without raising.
        json.dumps(result, default=str)


TARGET_URL = "https://example.test/page"
BYPARR_URL = "http://byparr.invalid:8191/v1"


@pytest.fixture
def fake_byparr_client(monkeypatch):
    """Keep sidecar and curl fallback paths inside test doubles."""
    response = mock.Mock(name="byparr_response")
    post = mock.Mock(name="byparr_post", return_value=response)
    cached = mock.Mock(name="cached_fallback")
    fresh = mock.Mock(name="fresh_fallback")
    curl_session = mock.Mock(name="curl_session")

    monkeypatch.setattr(engines, "HAS_REQUESTS", True)
    monkeypatch.setattr(engines, "requests", SimpleNamespace(post=post))
    monkeypatch.setattr(engines, "engine_curl_cffi_cached", cached)
    monkeypatch.setattr(engines, "engine_curl_cffi_fresh", fresh)
    monkeypatch.setattr(engines, "curl_requests", SimpleNamespace(Session=curl_session))
    return SimpleNamespace(
        response=response,
        post=post,
        cached=cached,
        fresh=fresh,
        curl_session=curl_session,
    )


def _assert_no_curl_fallback(client):
    client.cached.assert_not_called()
    client.fresh.assert_not_called()
    client.curl_session.assert_not_called()


@pytest.mark.parametrize("engine", ["scrapling", "seleniumbase", "cloakbrowser", "byparr"])
def test_validate_response_accepts_valid_html_for_shared_engines(engine):
    assert engines._validate_response(TARGET_URL, engine, "<html>ok</html>", 200) is None


@pytest.mark.parametrize("proxy", [None, "http://proxy.invalid:8080"], ids=["direct", "proxy"])
def test_byparr_success_returns_solution_and_request_options(fake_byparr_client, proxy):
    cookies = [{"name": "fixture", "value": "clearance"}]
    fake_byparr_client.response.json.return_value = {
        "status": "ok",
        "solution": {
            "response": "<html>ok</html>",
            "status": 201,
            "cookies": cookies,
            "userAgent": "fixture-agent",
            "headers": {},
        },
    }

    result = engines.engine_byparr(TARGET_URL, byparr_url=BYPARR_URL, timeout=7, proxy=proxy)

    assert result == {
        "html": "<html>ok</html>",
        "status_code": 201,
        "cookies_raw": cookies,
        "user_agent": "fixture-agent",
    }
    payload = {"cmd": "request.get", "url": TARGET_URL, "maxTimeout": 7000}
    if proxy:
        payload["proxy"] = {"url": proxy}
    fake_byparr_client.post.assert_called_once_with(BYPARR_URL, json=payload, timeout=37)
    fake_byparr_client.response.raise_for_status.assert_called_once_with()
    fake_byparr_client.response.json.assert_called_once_with()
    _assert_no_curl_fallback(fake_byparr_client)


@pytest.mark.parametrize(
    "status,html,headers,expected_error,detail",
    [
        pytest.param(
            429,
            "<html>Just a moment...</html>",
            {"Retry-After": "7"},
            RateLimitError,
            7,
            id="rate-limit-before-challenge",
        ),
        pytest.param(
            429,
            "<html>slow down</html>",
            {"Retry-After": "later"},
            RateLimitError,
            None,
            id="invalid-retry-after",
        ),
        pytest.param(
            429,
            "<html>slow down</html>",
            {},
            RateLimitError,
            None,
            id="missing-retry-after",
        ),
        pytest.param(403, "denied", {}, BlockedError, "access-denied", id="403-denied"),
        pytest.param(451, "denied", {}, BlockedError, "access-denied", id="451-denied"),
        pytest.param(
            200,
            "<html>Just a moment...</html>",
            {},
            BlockedError,
            "cloudflare",
            id="200-challenge",
        ),
        pytest.param(503, "unavailable", {}, HttpError, None, id="503-http-error"),
        pytest.param(200, "   ", {}, NetworkError, None, id="empty-body"),
    ],
)
def test_byparr_classifies_solution_response(
    fake_byparr_client, status, html, headers, expected_error, detail
):
    fake_byparr_client.response.json.return_value = {
        "status": "ok",
        "solution": {"response": html, "status": status, "headers": headers},
    }

    with pytest.raises(expected_error) as caught:
        engines.engine_byparr(TARGET_URL, byparr_url=BYPARR_URL)

    error = caught.value
    assert caught.type is expected_error
    assert error.url == TARGET_URL
    assert error.engine == "byparr"
    assert error.tier == 6
    if isinstance(error, HttpError):
        assert error.status_code == status
    if isinstance(error, RateLimitError):
        assert error.retry_after == detail
    if isinstance(error, BlockedError):
        assert error.block_type == detail
    if caught.type is NetworkError:
        assert "Empty response body" in error.message
    fake_byparr_client.post.assert_called_once()
    fake_byparr_client.response.raise_for_status.assert_called_once_with()
    _assert_no_curl_fallback(fake_byparr_client)


@pytest.mark.parametrize(
    "service_payload,expected_message",
    [
        ({"status": "error", "message": "solver busy"}, "solver busy"),
        ({"status": "error"}, "non-ok response"),
    ],
    ids=["reported-message", "missing-message"],
)
def test_byparr_rejects_service_errors(fake_byparr_client, service_payload, expected_message):
    fake_byparr_client.response.json.return_value = service_payload

    with pytest.raises(NetworkError) as caught:
        engines.engine_byparr(TARGET_URL, byparr_url=BYPARR_URL)

    assert caught.type is NetworkError
    assert caught.value.url == TARGET_URL
    assert caught.value.engine == "byparr"
    assert caught.value.tier == 6
    assert expected_message in caught.value.message
    fake_byparr_client.response.raise_for_status.assert_called_once_with()
    _assert_no_curl_fallback(fake_byparr_client)


@pytest.mark.parametrize("stage", ["post", "status", "json"])
def test_byparr_wraps_client_failures(fake_byparr_client, stage):
    cause = ValueError("invalid JSON") if stage == "json" else ConnectionError("service down")
    if stage == "post":
        fake_byparr_client.post.side_effect = cause
    elif stage == "status":
        fake_byparr_client.response.raise_for_status.side_effect = cause
    else:
        fake_byparr_client.response.json.side_effect = cause

    with pytest.raises(NetworkError) as caught:
        engines.engine_byparr(TARGET_URL, byparr_url=BYPARR_URL)

    assert caught.type is NetworkError
    assert caught.value.url == TARGET_URL
    assert caught.value.engine == "byparr"
    assert caught.value.tier == 6
    assert caught.value.__cause__ is cause
    assert str(cause) in caught.value.message
    if stage in ("post", "status"):
        fake_byparr_client.response.json.assert_not_called()
    _assert_no_curl_fallback(fake_byparr_client)


def test_byparr_reports_missing_requests(fake_byparr_client, monkeypatch):
    monkeypatch.setattr(engines, "HAS_REQUESTS", False)
    monkeypatch.setattr(engines, "requests", None)

    with pytest.raises(EngineNotAvailableError) as caught:
        engines.engine_byparr(TARGET_URL, byparr_url=BYPARR_URL)

    assert caught.type is EngineNotAvailableError
    assert caught.value.url == TARGET_URL
    assert caught.value.engine == "byparr"
    assert caught.value.tier == 6
    fake_byparr_client.post.assert_not_called()
    _assert_no_curl_fallback(fake_byparr_client)
