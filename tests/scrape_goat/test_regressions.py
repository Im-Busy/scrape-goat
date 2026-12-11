"""Deterministic repair regressions; browser adapters use SDK-shaped doubles."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from scrape_goat import engines
from scrape_goat.cli import cli_main, run
from scrape_goat.errors import BlockedError, HttpError, NetworkError, ScrapeResultError
from scrape_goat.mcp_server import create_mcp_server
from scrape_goat.parsers import parse
from scrape_goat.router import ScrapeRouter
from scrape_goat.session import RobotsCache, RungCache, SessionCache


def success(**kwargs):
    return {"html": "<html>ok</html>", "status_code": 200, "cookies_raw": [], "user_agent": "UA"}


def test_string_cache_directory(tmp_path):
    assert ScrapeRouter(cache_dir=str(tmp_path))._session_cache._dir == tmp_path


def test_explicit_tier_ignores_rung(tmp_path, monkeypatch):
    import scrape_goat.router as router_module

    early = MagicMock(side_effect=success)
    later = MagicMock(side_effect=success)
    monkeypatch.setattr(router_module, "ENGINES", [("curl_cffi_cached", early), ("byparr", later)])
    router = ScrapeRouter(cache_dir=tmp_path, respect_robots=False, classifier_level=6)
    router._rung_cache.save("example.com", "curl_cffi_cached", [], "")
    result = router.get("https://example.com")
    assert result.source == "byparr"
    early.assert_not_called()


def test_cold_tier_one_and_cache_history(tmp_path, monkeypatch):
    import scrape_goat.router as router_module

    monkeypatch.setattr(router_module, "ENGINES", [("curl_cffi_cached", success)])
    router = ScrapeRouter(cache_dir=tmp_path, respect_robots=False)
    first = router.get("https://example.com")
    assert first.ok
    second = router.get("https://example.com")
    assert second.ok and second.cached and len(second.retry_history) == 1
    assert router._rung_cache.load("example.com").user_agent == "UA"


@pytest.mark.parametrize("body,status", [("", 200), ("not found", 404)])
def test_router_does_not_accept_invalid_engine_output(tmp_path, monkeypatch, body, status):
    import scrape_goat.router as router_module

    monkeypatch.setattr(
        router_module,
        "ENGINES",
        [
            ("curl_cffi_cached", lambda **kw: {"html": body, "status_code": status}),
            ("curl_cffi_fresh", success),
        ],
    )
    router = ScrapeRouter(cache_dir=tmp_path, respect_robots=False)
    result = router.get("https://example.com", force_fresh=True)
    assert result.ok and result.source == "curl_cffi_fresh"
    assert result.retry_history[0].error is not None


def test_run_honors_tier():
    with patch("scrape_goat.cli.ScrapeRouter") as router:
        router.return_value.get.return_value = ScrapeResultError()
        run("https://example.com", tier=6, classifier_level=2)
    assert router.call_args.kwargs["tier_ceiling"] == 6
    assert router.call_args.kwargs["classifier_level"] == 2
    assert "max_tier" not in router.call_args.kwargs


@pytest.mark.parametrize(
    "flags,ceiling,level",
    [
        (["--tier", "6"], 6, None),
        (["--classifier-level", "6"], None, 6),
        (["--tier", "6", "--classifier-level", "2"], 6, 2),
    ],
)
def test_cli_separates_tier_ceiling_from_classifier(flags, ceiling, level):
    with patch("scrape_goat.cli.ScrapeRouter") as router:
        router.return_value.get.return_value = ScrapeResultError()
        cli_main(["scrape", "https://example.com", "--session", "none", *flags])
    assert router.call_args.kwargs.get("tier_ceiling") == ceiling
    assert router.call_args.kwargs["classifier_level"] == level
    assert "max_tier" not in router.call_args.kwargs


def test_curl_real_cookie_roundtrip(local_site):
    result = engines.engine_curl_cffi_fresh(local_site + "/page", timeout=2)
    assert result["cookies_raw"][0]["name"] == "fixture"
    echoed = engines.engine_curl_cffi_cached(
        local_site + "/echo-cookie", cookies=result["cookies_raw"], timeout=2
    )
    assert "fixture=yes" in echoed["html"]


def test_scrapling_seconds_cookies_and_proxy():
    response = SimpleNamespace(
        html_content="<html>ok</html>",
        status=200,
        cookies={"fixture": "yes"},
        headers={},
        request_headers={},
    )
    fetch = AsyncMock(return_value=response)
    with patch.object(engines, "StealthyFetcher", SimpleNamespace(async_fetch=fetch)):
        result = engines.engine_scrapling("https://example.com", timeout=7, proxy="http://proxy:80")
    assert fetch.call_args.kwargs["timeout"] == 7000
    assert fetch.call_args.kwargs["proxy"] == "http://proxy:80"
    assert result["cookies_raw"] == [{"name": "fixture", "value": "yes"}]


def test_byparr_must_not_impersonate_success_when_service_is_down():
    with patch.object(engines.requests, "post", side_effect=ConnectionError("sidecar down")):
        with patch.object(engines, "curl_requests") as curl:
            with pytest.raises(NetworkError, match="sidecar down"):
                engines.engine_byparr("https://example.com", timeout=2)
    curl.Session.assert_not_called()


def test_byparr_timeout_proxy_and_status():
    response = MagicMock()
    response.json.return_value = {
        "status": "ok",
        "solution": {"response": "missing", "status": 404},
    }
    with patch.object(engines.requests, "post", return_value=response) as post:
        with pytest.raises(HttpError):
            engines.engine_byparr("https://example.com", timeout=7, proxy="http://proxy:80")
    assert post.call_args.kwargs["json"]["maxTimeout"] == 7000
    assert post.call_args.kwargs["timeout"] == engines.BYPARR_RESPONSE_GRACE_SECONDS + 7
    assert post.call_args.kwargs["json"]["proxy"] == {"url": "http://proxy:80"}


def test_cloakbrowser_uses_response_status(monkeypatch):
    monkeypatch.setattr(engines, "HAS_CLOAKBROWSER", True)
    browser = MagicMock()
    page = browser.new_page.return_value
    page.goto.return_value.status = 404
    page.content.return_value = "<html>missing</html>"
    with patch.object(engines, "_cloakbrowser_launch", return_value=browser):
        with pytest.raises(HttpError):
            engines.engine_cloakbrowser("https://example.com")
    browser.close.assert_called_once()


def test_seleniumbase_rejects_challenge_and_honors_options(monkeypatch):
    monkeypatch.setattr(engines, "HAS_SELENIUMBASE", True)
    driver = MagicMock()
    driver.title = "Done"
    driver.page_source = "<html>Just a moment...</html>"
    driver.execute_script.return_value = 200
    with patch.object(engines, "Driver", return_value=driver) as factory:
        with patch.object(engines.time, "sleep"):
            with pytest.raises(BlockedError):
                engines.engine_seleniumbase("https://example.com", timeout=2, headless=False)
    assert factory.call_args.kwargs["headless"] is False
    driver.set_page_load_timeout.assert_called_once_with(2)
    driver.quit.assert_called_once()


def test_robots_preserves_origin(tmp_path):
    response = MagicMock()
    response.__enter__.return_value.read.return_value = b"User-agent: *\nDisallow: /private\n"
    cache = RobotsCache(cache_dir=tmp_path)
    with patch("urllib.request.urlopen", return_value=response) as fetch:
        assert cache.can_fetch("https://example.com/private") is False
    assert fetch.call_args.args[0] == "https://example.com/robots.txt"


def test_bs4_resolves_relative_urls():
    result = parse(
        '<a href="/next">Next</a><img src="pic.png">',
        url="https://example.com/page/",
        use_scrapling=False,
    )
    assert result.links == ["https://example.com/next"]
    assert result.images == ["https://example.com/page/pic.png"]


def test_mcp_scrapling_works_inside_tool_event_loop(monkeypatch, tmp_path):
    import scrape_goat.router as router_module

    response = SimpleNamespace(
        html_content="<html>ok</html>", status=200, cookies=[], headers={}, request_headers={}
    )
    monkeypatch.setattr(
        engines, "StealthyFetcher", SimpleNamespace(async_fetch=AsyncMock(return_value=response))
    )
    monkeypatch.setattr(router_module, "ENGINES", [("scrapling", engines.engine_scrapling)])
    monkeypatch.setattr(router_module, "_ENGINE_INDEX", {"scrapling": 0})
    server = create_mcp_server()
    tool = server._tool_manager._tools["scrape"]
    result = asyncio.run(
        tool.run(
            {
                "url": "https://example.com",
                "tier": 3,
                "force_fresh": True,
                "no_respect_robots": True,
            }
        )
    )
    assert result["ok"] is True


def test_cli_default_does_not_enable_crawl_delay():
    from scrape_goat.cli import RunResult

    with patch("scrape_goat.cli.run", return_value=RunResult(ScrapeResultError(), 2)) as helper:
        cli_main(["scrape", "https://example.com", "--json"])
    assert helper.call_args.kwargs["respect_crawl_delay"] is False


@pytest.mark.parametrize("cache_type", [SessionCache, RungCache])
def test_colliding_host_cache_roundtrips(cache_type, tmp_path: Path) -> None:
    """Reload both hosts from disk so an in-memory hit cannot hide a collision."""
    cache = cache_type(cache_dir=tmp_path)
    for host, engine in [("a.b.test", "scrapling"), ("a-b.test", "curl_cffi_fresh")]:
        cookies = [{"name": "clearance", "value": host}]
        if isinstance(cache, RungCache):
            cache.save(host, engine, cookies, host)
        else:
            cache.save(host, cookies, host)
    reloaded = cache_type(cache_dir=tmp_path)
    for host, engine in [("a.b.test", "scrapling"), ("a-b.test", "curl_cffi_fresh")]:
        entry = reloaded.load(host)
        assert entry is not None
        assert entry.cookies == [{"name": "clearance", "value": host}]
        assert entry.user_agent == host
        if isinstance(reloaded, RungCache):
            assert entry.engine == engine


@pytest.mark.parametrize("cache_type", [SessionCache, RungCache])
@pytest.mark.parametrize("stored_key", [None, "a-b.test"])
def test_session_and_rung_reject_wrong_identity(cache_type, stored_key, tmp_path: Path) -> None:
    cache = cache_type(cache_dir=tmp_path)
    if isinstance(cache, RungCache):
        cache.save("a.b.test", "scrapling", [{"name": "secret", "value": "one"}], "ua")
    else:
        cache.save("a.b.test", [{"name": "secret", "value": "one"}], "ua")
    path = cache._domain_path("a.b.test")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if stored_key is None:
        payload.pop("key", None)
    else:
        payload["key"] = stored_key
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert cache_type(cache_dir=tmp_path).load("a.b.test") is None


def _robots_response(raw: str) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value.read.return_value = raw.encode("utf-8")
    return response


def test_colliding_robots_origins_roundtrip(tmp_path: Path) -> None:
    cache = RobotsCache(cache_dir=tmp_path)
    with patch(
        "urllib.request.urlopen",
        side_effect=[
            _robots_response("User-agent: *\nDisallow: /private\nCrawl-delay: 1\n"),
            _robots_response("User-agent: *\nAllow: /\nCrawl-delay: 2\n"),
        ],
    ):
        assert cache.can_fetch("https://a.b.test/private") is False
        assert cache.can_fetch("https://a-b.test/private") is True
    reloaded = RobotsCache(cache_dir=tmp_path)
    with patch("urllib.request.urlopen", side_effect=AssertionError("unexpected fetch")) as fetch:
        assert reloaded.can_fetch("https://a.b.test/private") is False
        assert reloaded.can_fetch("https://a-b.test/private") is True
        assert reloaded.crawl_delay("https://a.b.test/") == 1
        assert reloaded.crawl_delay("https://a-b.test/") == 2
    fetch.assert_not_called()


@pytest.mark.parametrize("stored_key", [None, "https://a-b.test"])
def test_robots_refetches_after_identity_mismatch(stored_key, tmp_path: Path) -> None:
    cache = RobotsCache(cache_dir=tmp_path)
    with patch(
        "urllib.request.urlopen", return_value=_robots_response("User-agent: *\nAllow: /\n")
    ):
        assert cache.can_fetch("https://a.b.test/private") is True
    path = cache._domain_path("https://a.b.test")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if stored_key is None:
        payload.pop("key", None)
    else:
        payload["key"] = stored_key
    path.write_text(json.dumps(payload), encoding="utf-8")
    with patch(
        "urllib.request.urlopen",
        return_value=_robots_response("User-agent: *\nDisallow: /private\n"),
    ) as fetch:
        assert RobotsCache(cache_dir=tmp_path).can_fetch("https://a.b.test/private") is False
    fetch.assert_called_once_with("https://a.b.test/robots.txt", timeout=10)


@pytest.mark.parametrize(
    "cache_type,prefix,key",
    [
        (SessionCache, "cf_session", "a.b.test"),
        (RungCache, "rung", "a.b.test"),
        (RobotsCache, "robots", "https://a.b.test"),
    ],
)
def test_ambiguous_legacy_cache_is_not_reused(cache_type, prefix, key, tmp_path: Path) -> None:
    legacy_name = "".join(char if char.isalnum() else "_" for char in key)
    legacy = tmp_path / f"{prefix}_{legacy_name}.json"
    legacy.write_text(
        json.dumps(
            {
                "timestamp": time.time(),
                "engine": "scrapling",
                "cookies": [{"name": "x", "value": "y"}],
                "robots_txt": "User-agent: *\nDisallow: /\n",
            }
        ),
        encoding="utf-8",
    )
    cache = cache_type(cache_dir=tmp_path)
    if isinstance(cache, RobotsCache):
        with patch(
            "urllib.request.urlopen", return_value=_robots_response("User-agent: *\nAllow: /\n")
        ):
            assert cache.can_fetch(key + "/private") is True
    else:
        assert cache.load(key) is None
    assert legacy.exists()  # Ignore old records rather than deleting user cache files.


@pytest.mark.parametrize(
    "cache_type,key",
    [
        (SessionCache, "A.B.TEST"),
        (RungCache, "A.B.TEST"),
        (RobotsCache, "HTTPS://A.B.TEST"),
    ],
)
def test_cache_filename_digests_canonical_key(cache_type, key, tmp_path: Path) -> None:
    cache = cache_type(cache_dir=tmp_path)
    digest = hashlib.sha256(key.lower().encode("utf-8")).hexdigest()
    assert cache._domain_path(key).name.endswith(f"_v2_{digest}.json")
    assert cache._domain_path(key) == cache._domain_path(key.lower())


@pytest.mark.parametrize("first_fails", [False, True])
def test_concurrent_driver_startup_restores_stdout(monkeypatch, first_fails: bool) -> None:
    """Force reversed redirect exits on broken code; fixed code serializes startup."""
    protocol, diagnostics = io.StringIO(), io.StringIO()
    first_entered, second_entered, second_attempted = Event(), Event(), Event()
    release_first, release_second = Event(), Event()

    def driver_factory(**kwargs):
        first = kwargs["agent"] == "first"
        (first_entered if first else second_entered).set()
        assert (release_first if first else release_second).wait(5)
        print("first diagnostic" if first else "second diagnostic")
        if first and first_fails:
            raise RuntimeError("startup failed")
        driver = MagicMock()
        driver.title = "Fixture"
        driver.page_source = "<html>fixture</html>"
        driver.execute_script.side_effect = [200, "ua"]
        return driver

    def scrape_second():
        second_attempted.set()
        return engines.engine_seleniumbase("https://a-b.test", user_agent="second")

    monkeypatch.setattr(engines, "HAS_SELENIUMBASE", True)
    monkeypatch.setattr(engines, "Driver", driver_factory)
    with patch.object(sys, "stdout", protocol), patch.object(sys, "stderr", diagnostics):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(engines.engine_seleniumbase, "https://a.b.test", user_agent="first")
            try:
                assert first_entered.wait(5)
                second = pool.submit(scrape_second)
                assert second_attempted.wait(5)
                overlapped = second_entered.wait(0.25)
                release_first.set()
                if first_fails:
                    with pytest.raises(NetworkError, match="startup failed"):
                        first.result(timeout=5)
                else:
                    first.result(timeout=5)
                assert second_entered.wait(5)
                release_second.set()
                second.result(timeout=5)
                restored = sys.stdout is protocol
            finally:
                release_first.set()
                release_second.set()
        assert protocol.getvalue() == ""
        assert restored
        assert not overlapped
        assert diagnostics.getvalue() == "first diagnostic\nsecond diagnostic\n"
