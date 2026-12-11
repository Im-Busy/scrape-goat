"""Compatibility of the public engine facade and its registered callables."""

from __future__ import annotations

import builtins
import importlib.util
import inspect
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from scrape_goat import engines
from scrape_goat import router as router_module
from scrape_goat.errors import EngineNotAvailableError, HttpError, NetworkError, RateLimitError

URL = "https://example.test/page"
ENGINE_NAMES = (
    "curl_cffi_cached",
    "curl_cffi_fresh",
    "scrapling",
    "seleniumbase",
    "cloakbrowser",
    "byparr",
)


def test_registry_identity_order_and_public_signatures():
    assert engines.ENGINES is router_module.ENGINES
    assert tuple(name for name, _ in engines.ENGINES) == ENGINE_NAMES
    expected_parameters = {
        "curl_cffi_cached": ("url", "cookies", "user_agent", "proxy", "timeout", "__"),
        "curl_cffi_fresh": ("url", "proxy", "timeout", "user_agent", "__"),
        "scrapling": ("url", "headless", "timeout", "proxy", "cookies", "user_agent", "__"),
        "seleniumbase": ("url", "timeout", "headless", "proxy", "user_agent", "__"),
        "cloakbrowser": (
            "url",
            "headless",
            "timeout",
            "proxy",
            "headers",
            "cookies",
            "user_agent",
            "stealth",
            "__",
        ),
        "byparr": ("url", "byparr_url", "timeout", "proxy", "__"),
    }
    defaults = {
        "cookies": None,
        "user_agent": "",
        "proxy": None,
        "timeout": 30,
        "headless": True,
        "headers": None,
        "stealth": True,
        "byparr_url": "http://localhost:8191/v1",
    }
    for name, registered in engines.ENGINES:
        assert registered is getattr(engines, f"engine_{name}")
        assert registered.__module__ == "scrape_goat.engines"
        signature = inspect.signature(registered)
        assert tuple(signature.parameters) == expected_parameters[name]
        assert signature.return_annotation == "EngineResult"
        for parameter_name, parameter in signature.parameters.items():
            if parameter_name == "url":
                assert parameter.default is inspect.Parameter.empty
            elif parameter_name == "__":
                assert parameter.kind is inspect.Parameter.VAR_KEYWORD
            elif parameter_name == "timeout" and name == "byparr":
                assert parameter.default == 70
            else:
                assert parameter.default == defaults[parameter_name]

    before = list(engines.ENGINES)
    try:
        engines.ENGINES[:] = before[::-1]
        assert router_module.ENGINES == before[::-1]
    finally:
        engines.ENGINES[:] = before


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
def test_registered_callable_observes_late_unavailable_flag(monkeypatch, name, flag):
    registered = dict(engines.ENGINES)[name]
    monkeypatch.setattr(engines, flag, False)
    with pytest.raises(EngineNotAvailableError) as caught:
        registered(URL)
    assert caught.value.engine == name
    assert caught.value.tier == engines.ENGINE_TIER[name]


@pytest.mark.parametrize("name", ["curl_cffi_cached", "curl_cffi_fresh"])
def test_registered_curl_uses_late_client_and_helpers(monkeypatch, name):
    registered = dict(engines.ENGINES)[name]
    session = MagicMock()
    session.get.return_value = SimpleNamespace(status_code=200, text="<html>ok</html>", headers={})
    extract = MagicMock(return_value=[{"name": "fixture", "value": "value"}])
    blocked = MagicMock(return_value=False)
    monkeypatch.setattr(engines, "HAS_CURL_CFFI", True)
    monkeypatch.setattr(engines, "curl_requests", SimpleNamespace(Session=lambda: session))
    monkeypatch.setattr(engines, "_extract_curl_cffi_cookies", extract)
    monkeypatch.setattr(engines, "_is_cloudflare_block", blocked)

    result = registered(URL, user_agent="test-agent", timeout=7, extra="ignored")

    assert result["cookies_raw"] == [{"name": "fixture", "value": "value"}]
    assert result["user_agent"] == "test-agent"
    extract.assert_called_once_with(session)
    blocked.assert_called_once_with("<html>ok</html>", 200)
    session.close.assert_called_once_with()


@pytest.mark.parametrize("name", ["curl_cffi_cached", "curl_cffi_fresh"])
@pytest.mark.parametrize(
    "status,error",
    [(403, HttpError), (429, RateLimitError)],
)
def test_registered_curl_preserves_error_order_and_cleanup(monkeypatch, name, status, error):
    registered = dict(engines.ENGINES)[name]
    session = MagicMock()
    session.get.return_value = SimpleNamespace(
        status_code=status, text="Just a moment...", headers={"Retry-After": "9"}
    )
    blocked = MagicMock()
    monkeypatch.setattr(engines, "HAS_CURL_CFFI", True)
    monkeypatch.setattr(engines, "curl_requests", SimpleNamespace(Session=lambda: session))
    monkeypatch.setattr(engines, "_is_cloudflare_block", blocked)

    with pytest.raises(error) as caught:
        registered(URL)
    assert type(caught.value) is error
    assert caught.value.engine == name
    if status == 429:
        assert caught.value.retry_after == 9
    blocked.assert_not_called()
    session.close.assert_called_once_with()


def test_registered_scrapling_uses_late_fetcher_and_helpers(monkeypatch):
    registered = dict(engines.ENGINES)["scrapling"]
    response = SimpleNamespace(
        html_content="<html>ok</html>",
        status=200,
        cookies={"session": "value"},
        request_headers={"user-agent": "actual-agent"},
        headers={"X-Test": "yes"},
    )
    fetch = AsyncMock(return_value=response)
    normalize = MagicMock(return_value=[{"name": "session", "value": "value", "url": URL}])
    validate = MagicMock()
    monkeypatch.setattr(engines, "HAS_SCRAPLING", True)
    monkeypatch.setattr(engines, "StealthyFetcher", SimpleNamespace(async_fetch=fetch))
    monkeypatch.setattr(engines, "_browser_cookies", normalize)
    monkeypatch.setattr(engines, "_validate_response", validate)

    result = registered(URL, cookies=[{"name": "session", "value": "value"}], timeout=7)

    assert result["user_agent"] == "actual-agent"
    assert result["cookies_raw"] == [{"name": "session", "value": "value"}]
    assert fetch.await_args.kwargs["timeout"] == 7000
    assert fetch.await_args.kwargs["cookies"] == normalize.return_value
    validate.assert_called_once_with(URL, "scrapling", "<html>ok</html>", 200, response.headers)


def test_registered_selenium_uses_late_lock_driver_and_validation(monkeypatch):
    registered = dict(engines.ENGINES)["seleniumbase"]
    driver = MagicMock()
    driver.title = "Ready"
    driver.page_source = "<html>ok</html>"
    driver.execute_script.side_effect = [200, "browser-agent"]
    driver.get_cookies.return_value = []
    lock = MagicMock()
    redirect = MagicMock()
    factory = MagicMock(return_value=driver)
    validate = MagicMock()
    monkeypatch.setattr(engines, "HAS_SELENIUMBASE", True)
    monkeypatch.setattr(engines, "Driver", factory)
    monkeypatch.setattr(engines, "_SELENIUMBASE_STARTUP_LOCK", lock)
    monkeypatch.setattr(engines, "redirect_stdout", redirect)
    monkeypatch.setattr(engines, "_validate_response", validate)

    result = registered(URL, timeout=7, headless=False, user_agent="requested-agent")

    assert result["user_agent"] == "browser-agent"
    lock.__enter__.assert_called_once_with()
    lock.__exit__.assert_called_once()
    redirect.assert_called_once_with(engines.sys.stderr)
    assert factory.call_args.kwargs["headless"] is False
    assert factory.call_args.kwargs["agent"] == "requested-agent"
    validate.assert_called_once_with(URL, "seleniumbase", "<html>ok</html>", 200)
    driver.quit.assert_called_once_with()


def test_registered_selenium_closes_driver_on_failure(monkeypatch):
    registered = dict(engines.ENGINES)["seleniumbase"]
    driver = MagicMock()
    driver.get.side_effect = OSError("navigation failed")
    failure = NetworkError(url=URL, tier=4, engine="seleniumbase", message="mapped failure")
    mapper = MagicMock(return_value=failure)
    monkeypatch.setattr(engines, "HAS_SELENIUMBASE", True)
    monkeypatch.setattr(engines, "Driver", MagicMock(return_value=driver))
    monkeypatch.setattr(engines, "_browser_failure", mapper)

    with pytest.raises(NetworkError) as caught:
        registered(URL)
    assert caught.value is failure
    assert str(caught.value.__cause__) == "navigation failed"
    mapper.assert_called_once()
    driver.quit.assert_called_once_with()


def test_registered_cloak_uses_late_client_helpers_and_closes(monkeypatch):
    registered = dict(engines.ENGINES)["cloakbrowser"]
    browser = MagicMock()
    page = browser.new_page.return_value
    page.goto.return_value = SimpleNamespace(status=200, headers={})
    page.content.return_value = "<html>ok</html>"
    page.context.cookies.return_value = [{"name": "fixture", "value": "value"}]
    page.evaluate.return_value = "browser-agent"
    normalize = MagicMock(return_value=[{"name": "fixture", "value": "value", "url": URL}])
    validate = MagicMock()
    monkeypatch.setattr(engines, "HAS_CLOAKBROWSER", True)
    monkeypatch.setattr(engines, "_cloakbrowser_launch", MagicMock(return_value=browser))
    monkeypatch.setattr(engines, "_browser_cookies", normalize)
    monkeypatch.setattr(engines, "_validate_response", validate)

    result = registered(URL, cookies=[{"name": "fixture", "value": "value"}], timeout=7)

    assert result["user_agent"] == "browser-agent"
    page.context.add_cookies.assert_called_once_with(normalize.return_value)
    validate.assert_called_once_with(URL, "cloakbrowser", "<html>ok</html>", 200, {})
    browser.close.assert_called_once_with()


def test_registered_cloak_uses_late_install_message(monkeypatch):
    registered = dict(engines.ENGINES)["cloakbrowser"]
    monkeypatch.setattr(engines, "HAS_CLOAKBROWSER", False)
    monkeypatch.setattr(engines, "CLOAKBROWSER_INSTALL_MSG", "custom install guidance")
    with pytest.raises(EngineNotAvailableError, match="custom install guidance"):
        registered(URL)


def test_registered_byparr_uses_late_client_validator_and_grace(monkeypatch):
    registered = dict(engines.ENGINES)["byparr"]
    response = MagicMock()
    response.json.return_value = {
        "status": "ok",
        "solution": {"response": "<html>ok</html>", "status": 200},
    }
    post = MagicMock(return_value=response)
    validate = MagicMock()
    fallback = MagicMock()
    monkeypatch.setattr(engines, "HAS_REQUESTS", True)
    monkeypatch.setattr(engines, "requests", SimpleNamespace(post=post))
    monkeypatch.setattr(engines, "BYPARR_RESPONSE_GRACE_SECONDS", 41)
    monkeypatch.setattr(engines, "_validate_response", validate)
    monkeypatch.setattr(engines, "engine_curl_cffi_cached", fallback)
    monkeypatch.setattr(engines, "engine_curl_cffi_fresh", fallback)

    result = registered(URL, timeout=7)

    assert result["html"] == "<html>ok</html>"
    assert post.call_args.kwargs["timeout"] == 48
    validate.assert_called_once_with(URL, "byparr", "<html>ok</html>", 200, None)
    fallback.assert_not_called()


def test_optional_import_guards_in_fresh_module(monkeypatch):
    original_import = builtins.__import__
    blocked = {"curl_cffi", "requests", "scrapling.fetchers", "seleniumbase", "cloakbrowser"}

    def guarded_import(name, *args, **kwargs):
        if name in blocked:
            raise ImportError(f"unavailable fixture: {name}")
        return original_import(name, *args, **kwargs)

    name = "scrape_goat._engine_import_guard_fixture"
    spec = importlib.util.spec_from_file_location(name, engines.__file__)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(builtins, "__import__", guarded_import)
    spec.loader.exec_module(module)

    assert not any(
        (
            module.HAS_CURL_CFFI,
            module.HAS_REQUESTS,
            module.HAS_SCRAPLING,
            module.HAS_SELENIUMBASE,
            module.HAS_CLOAKBROWSER,
        )
    )
    assert tuple(engine_name for engine_name, _ in module.ENGINES) == ENGINE_NAMES
    for engine_name, registered in module.ENGINES:
        with pytest.raises(EngineNotAvailableError) as caught:
            registered(URL)
        assert caught.value.engine == engine_name


def test_router_consumes_registered_callable_after_late_patch(monkeypatch, tmp_path):
    registered = dict(engines.ENGINES)["curl_cffi_cached"]
    session = MagicMock()
    session.get.return_value = SimpleNamespace(status_code=200, text="<html>ok</html>", headers={})
    monkeypatch.setattr(engines, "HAS_CURL_CFFI", True)
    monkeypatch.setattr(engines, "curl_requests", SimpleNamespace(Session=lambda: session))
    monkeypatch.setattr(engines, "_extract_curl_cffi_cookies", MagicMock(return_value=[]))
    monkeypatch.setattr(engines, "_is_cloudflare_block", MagicMock(return_value=False))
    before = list(engines.ENGINES)
    try:
        engines.ENGINES[:] = [("curl_cffi_cached", registered)]
        router = router_module.ScrapeRouter(
            cache_dir=tmp_path, respect_robots=False, classifier_level=1
        )
        result = router.get(URL, force_fresh=True)
    finally:
        engines.ENGINES[:] = before

    assert result.ok
    assert result.source == "curl_cffi_cached"
    session.close.assert_called_once_with()
