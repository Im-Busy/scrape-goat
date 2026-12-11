"""Exercise routing, local HTTP errors, optional SDKs and cache failure paths."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from scrape_goat import engines
from scrape_goat.classifier import TierClassifier
from scrape_goat.cli import _result_to_dict, cli_main, run
from scrape_goat.errors import (
    BlockedError,
    EngineNotAvailableError,
    HttpError,
    NetworkError,
    RateLimitError,
    ScrapeResultError,
)
from scrape_goat.mcp_server import create_mcp_server
from scrape_goat.router import ScrapeRouter
from scrape_goat.session import RobotsCache, RungCache, SessionCache


@pytest.mark.parametrize("name", ["curl_cffi_cached", "curl_cffi_fresh"])
@pytest.mark.parametrize(
    "path,error",
    [
        ("missing", HttpError),
        ("limited", RateLimitError),
        ("challenge", BlockedError),
        ("slow", NetworkError),
    ],
)
def test_curl_local_errors(name, path, error, local_site):
    with pytest.raises(error) as exc:
        dict(engines.ENGINES)[name](local_site + "/" + path, timeout=1)
    if path == "limited":
        assert exc.value.retry_after == 7


@pytest.mark.parametrize(
    "name,flag",
    [
        ("curl_cffi_cached", "HAS_CURL_CFFI"),
        ("curl_cffi_fresh", "HAS_CURL_CFFI"),
        ("scrapling", "HAS_SCRAPLING"),
        ("seleniumbase", "HAS_SELENIUMBASE"),
        ("cloakbrowser", "HAS_CLOAKBROWSER"),
        ("byparr", "HAS_REQUESTS"),
    ],
)
def test_missing_clients(name, flag, monkeypatch):
    monkeypatch.setattr(engines, flag, False)
    with pytest.raises(EngineNotAvailableError):
        dict(engines.ENGINES)[name]("https://example.com")
    assert ScrapeRouter(session="none").engine_status()[name] is False


@pytest.mark.parametrize("name", ["scrapling", "seleniumbase", "cloakbrowser", "byparr"])
@pytest.mark.parametrize(
    "status,html,error",
    [
        (200, "<html>ok</html>", None),
        (404, "<html>missing</html>", HttpError),
        (429, "<html>slow down</html>", RateLimitError),
        (200, "<html>Just a moment...</html>", BlockedError),
        (200, "", NetworkError),
    ],
)
def test_browser_sdk_contracts(name, status, html, error, monkeypatch):
    """No browser or external service is launched by these adapter checks."""
    response = SimpleNamespace(
        html_content=html,
        status=status,
        cookies=[],
        headers={"Retry-After": "9"},
        request_headers={},
    )
    monkeypatch.setattr(engines, "HAS_SCRAPLING", True)
    monkeypatch.setattr(engines, "HAS_SELENIUMBASE", True)
    monkeypatch.setattr(engines, "HAS_CLOAKBROWSER", True)
    monkeypatch.setattr(
        engines, "StealthyFetcher", SimpleNamespace(async_fetch=AsyncMock(return_value=response))
    )
    driver = MagicMock()
    driver.title = "Done"
    driver.page_source = html
    driver.execute_script.side_effect = [status, "fixture-ua"]
    monkeypatch.setattr(engines, "Driver", MagicMock(return_value=driver))
    browser = MagicMock()
    page = browser.new_page.return_value
    page.goto.return_value.status = status
    page.goto.return_value.headers = {"Retry-After": "9"}
    page.content.return_value = html
    monkeypatch.setattr(engines, "_cloakbrowser_launch", MagicMock(return_value=browser))
    remote = MagicMock()
    remote.json.return_value = {
        "status": "ok",
        "solution": {
            "status": status,
            "response": html,
            "headers": {"Retry-After": "9"},
        },
    }
    monkeypatch.setattr(engines.requests, "post", MagicMock(return_value=remote))
    engine = dict(engines.ENGINES)[name]
    if error:
        with pytest.raises(error):
            engine("https://example.com", timeout=1)
    else:
        result = engine("https://example.com", timeout=1)
        assert result["status_code"] == 200
    if name == "seleniumbase":
        driver.quit.assert_called_once()
    if name == "cloakbrowser":
        browser.close.assert_called_once()


def test_missing_browser_binary_is_not_network_error(monkeypatch):
    monkeypatch.setattr(engines, "HAS_SCRAPLING", True)
    monkeypatch.setattr(
        engines,
        "StealthyFetcher",
        SimpleNamespace(
            async_fetch=AsyncMock(
                side_effect=RuntimeError("Executable doesn't exist at missing/chrome.exe")
            )
        ),
    )
    with pytest.raises(EngineNotAvailableError):
        engines.engine_scrapling("https://example.com")


@pytest.mark.parametrize(
    "kwargs",
    [{"timeout": 0}, {"timeout": -1}, {"tier": 7}, {"classifier_level": 0}],
)
def test_invalid_options_fail_before_request(kwargs):
    with pytest.raises(ValueError):
        run("https://example.com", **kwargs)


@pytest.mark.parametrize(
    "url", ["bad", "https://", "https://[", "https://example.com:bad", "file:///tmp/page"]
)
def test_invalid_urls_all_entrypoints(url, capsys, tmp_path):
    with pytest.raises(ValueError):
        ScrapeRouter(cache_dir=tmp_path, session="none").get(url)
    assert cli_main(["scrape", url, "--json"]) == 5
    tool = create_mcp_server()._tool_manager._tools["scrape"]
    result = asyncio.run(tool.run({"url": url, "session": "none"}))
    assert result["ok"] is False and result["error"]["type"] == "ValueError"


def test_env_defaults_and_explicit_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("SCRAPE_GOAT_RESPECT_ROBOTS", "0")
    monkeypatch.setenv("SCRAPE_GOAT_RESPECT_CRAWL_DELAY", "1")
    monkeypatch.setenv("SCRAPE_GOAT_PROXY", "http://proxy:80")
    monkeypatch.setenv("SCRAPE_GOAT_UA", "fixture-ua")
    router = ScrapeRouter(cache_dir=tmp_path, session="none")
    assert not router.respect_robots and router.respect_crawl_delay
    assert router.proxy == "http://proxy:80" and router.user_agent == "fixture-ua"
    assert ScrapeRouter(cache_dir=tmp_path, respect_robots=True, session="none").respect_robots


def test_local_robots_gate_delay_and_bypass(local_site, tmp_path):
    cache = RobotsCache(cache_dir=tmp_path)
    assert cache.can_fetch(local_site + "/private") is False
    assert cache.crawl_delay(local_site) == 0.1
    router = ScrapeRouter(
        cache_dir=tmp_path,
        respect_crawl_delay=True,
        session="none",
        tier_ceiling=2,
    )
    assert router.get(local_site + "/private", force_fresh=True).source == "blocked-by-robots"
    with patch("time.sleep") as sleep:
        assert router.get(local_site + "/page").ok
    sleep.assert_called_once_with(0.1)
    router.respect_robots = False
    router.respect_crawl_delay = False
    assert router.get(local_site + "/private").ok


def test_robots_fail_open_and_absent_cache(tmp_path):
    cache = RobotsCache(cache_dir=tmp_path)
    with patch("urllib.request.urlopen", side_effect=OSError("offline")) as fetch:
        assert cache.can_fetch("https://example.com/private") is None
        assert cache.can_fetch("https://example.com/private") is None
        assert RobotsCache(cache_dir=tmp_path).can_fetch("https://example.com/private") is None
    fetch.assert_called_once()


@pytest.mark.parametrize("cls", [SessionCache, RungCache])
@pytest.mark.parametrize("payload", ["not-json", "[]", '{"timestamp":"invalid"}'])
def test_malformed_cache_is_ignored(cls, payload, tmp_path):
    cache = cls(cache_dir=tmp_path)
    cache._domain_path("example.com").write_text(payload)
    assert cache.load("example.com") is None


def test_cache_roundtrip_expiry_and_evict(tmp_path):
    session = SessionCache(cache_dir=tmp_path)
    cookies = [{"name": "fixture", "value": "yes"}]
    session.save("example.com", cookies, "ua")
    assert session.load("example.com").cookies == cookies
    assert SessionCache(cache_dir=tmp_path, max_age=0).load("example.com") is None
    rung = RungCache(cache_dir=tmp_path)
    rung.save("example.com", "scrapling", cookies, "ua")
    assert RungCache(cache_dir=tmp_path).load("example.com").user_agent == "ua"
    assert RungCache(cache_dir=tmp_path, max_age=0).load("example.com") is None
    rung.evict("example.com")
    assert rung.load("example.com") is None
    rung.save("example.com", "byparr", cookies, "ua")
    assert rung.load("example.com") is None


@pytest.mark.parametrize(
    "url,context,tier",
    [
        ("https://example.com", {}, 1),
        ("https://www.cloudflare.com", {}, 4),
        ("http://example.onion", {}, 6),
        ("https://unknown.test/login", {}, 2),
        ("http://127.0.0.1:8080", {}, 2),
        ("https://unknown.test", {"server_hint": "cloudflare"}, 2),
        (
            "https://unknown.test",
            {"prior_tiers_failed": [1], "last_failure_reason": "js-required"},
            3,
        ),
        ("https://example.com", {"prior_tiers_failed": [1, 2, 3, 4, 5]}, 6),
    ],
)
def test_classifier_routes_offline(url, context, tier):
    assert TierClassifier().predict(url, context) == tier


def test_cli_scrape_local_json_and_options(local_site, capsys, tmp_path):
    assert (
        cli_main(
            [
                "scrape",
                local_site + "/page",
                "--tier",
                "2",
                "--classifier-level",
                "2",
                "--max-tier",
                "2",
                "--session",
                "none",
                "--cache-dir",
                str(tmp_path),
                "--timeout",
                "2",
                "--force-fresh",
                "--no-respect-robots",
                "--no-respect-crawl-delay",
                "--verbose",
                "--json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["source"] == "curl_cffi_fresh"
    assert payload["parsed"]["title"] == "Fixture"
    assert payload["retry_history"][0]["tier"] == 2


def test_mcp_engine_inventory_does_not_claim_readiness():
    tool = create_mcp_server()._tool_manager._tools["engines"]
    payload = asyncio.run(tool.run({}))
    for row in payload["engines"]:
        assert row["readiness"] == ("not_checked" if row["installed"] else "unavailable")


def test_error_module_direct_smoke(tmp_path: Path) -> None:
    """Keep direct-script class identities distinct from imported package types."""
    source = Path(__file__).resolve().parents[2] / "src" / "scrape_goat" / "errors.py"
    result = subprocess.run(
        [sys.executable, "-B", str(source)],
        cwd=tmp_path,
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "APPDATA": str(tmp_path),
            "LOCALAPPDATA": str(tmp_path),
            "TEMP": str(tmp_path),
            "TMP": str(tmp_path),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONIOENCODING": "utf-8",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "All errors.py smoke tests PASSED." in result.stdout
