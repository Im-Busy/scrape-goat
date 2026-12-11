"""Offline real-router tests for deferred engines and single-attempt routing."""

from types import SimpleNamespace

import pytest

import scrape_goat.router as router_module
from scrape_goat.errors import NetworkError, ScrapeResultError
from scrape_goat.router import ScrapeResult, ScrapeRouter


def make_router(tmp_path, **settings):
    return ScrapeRouter(
        cache_dir=tmp_path,
        proxy=None,
        user_agent="synthetic-test",
        respect_robots=False,
        respect_crawl_delay=False,
        **settings,
    )


def configure_engines(monkeypatch, failing):
    calls = []
    entries = []
    for name in router_module.ENGINE_TIER:

        def engine(url, _name=name, **kwargs):
            calls.append(_name)
            if _name in failing:
                raise NetworkError(
                    url, router_module.ENGINE_TIER[_name], _name, "synthetic failure"
                )
            return {"html": "<html><body>Actual content</body></html>", "status_code": 200}

        entries.append((name, engine))
    monkeypatch.setattr(router_module, "ENGINES", entries)
    return calls


def test_cached_failed_winner_is_not_retried(monkeypatch, tmp_path):
    calls = configure_engines(monkeypatch, {"scrapling", "curl_cffi_cached", "curl_cffi_fresh"})
    router = make_router(tmp_path)
    monkeypatch.setattr(
        router._rung_cache,
        "load",
        lambda domain: SimpleNamespace(engine="scrapling", cookies=[], user_agent=""),
    )
    monkeypatch.setattr(router._rung_cache, "evict", lambda domain: None)
    result = router.get("https://ordinary.test/")
    assert isinstance(result, ScrapeResult)
    assert calls == ["scrapling", "curl_cffi_cached", "curl_cffi_fresh", "seleniumbase"]
    assert len(calls) == len(set(calls))


def test_deferred_engine_is_excluded_even_when_cached(monkeypatch, tmp_path):
    calls = configure_engines(monkeypatch, set())
    router = make_router(tmp_path, deferred_engines={"scrapling": "runtime not validated"})
    monkeypatch.setattr(
        router._rung_cache,
        "load",
        lambda domain: SimpleNamespace(engine="scrapling", cookies=[], user_agent=""),
    )
    result = router.get("https://ordinary.test/")
    assert result.ok
    assert calls == ["curl_cffi_cached"]
    plan = router.engine_plan()
    assert "scrapling" not in plan["active"]
    assert plan["retest_later"][0]["recommendation"] == "Test again if necessary in the future"


def test_all_deferred_returns_explicit_error_without_fetching(monkeypatch, tmp_path):
    calls = configure_engines(monkeypatch, set())
    router = make_router(
        tmp_path, deferred_engines={name: "test again later" for name in router_module.ENGINE_TIER}
    )
    result = router.get("https://ordinary.test/")
    assert isinstance(result, ScrapeResultError)
    assert result.error is not None
    assert not result.ok and not calls
    assert "deferred" in result.error.message.lower()


@pytest.mark.parametrize("name", ["unknown", ""])
def test_invalid_deferred_engine_rejected_before_cache_setup(name, tmp_path):
    with pytest.raises(ValueError, match="Unknown deferred engine"):
        make_router(tmp_path / "not-created", deferred_engines={name: "not validated"})
    assert not (tmp_path / "not-created").exists()


def test_explicit_deferred_start_uses_remaining_higher_engine(monkeypatch, tmp_path):
    calls = configure_engines(monkeypatch, set())
    router = make_router(
        tmp_path, classifier_level=3, deferred_engines={"scrapling": "retest future"}
    )
    result = router.get("https://ordinary.test/")
    assert result.ok
    assert calls == ["seleniumbase"]


def test_no_compatible_higher_engine_is_explicit_error(monkeypatch, tmp_path):
    calls = configure_engines(monkeypatch, set())
    router = make_router(tmp_path, deferred_engines={"byparr": "service not validated"})
    result = router.get("http://hidden.onion/")
    assert isinstance(result, ScrapeResultError)
    assert result.error is not None and not calls


@pytest.mark.parametrize("cache", ["rung", "session"])
def test_cached_only_remaining_failure_preserves_final_error(monkeypatch, tmp_path, cache):
    engine = "curl_cffi_cached"
    calls = configure_engines(monkeypatch, {engine})
    router = make_router(
        tmp_path,
        deferred_engines={
            name: "retest future" for name in router_module.ENGINE_TIER if name != engine
        },
    )
    cached = SimpleNamespace(engine=engine, cookies=[], user_agent="", age_seconds=0)
    monkeypatch.setattr(
        router._rung_cache, "load", lambda domain: cached if cache == "rung" else None
    )
    monkeypatch.setattr(router._rung_cache, "evict", lambda domain: None)
    monkeypatch.setattr(router._session_cache, "load", lambda domain: cached)

    result = router.get("https://ordinary.test/")

    assert isinstance(result, ScrapeResultError)
    assert isinstance(result.error, NetworkError)
    assert result.error.engine == engine
    assert result.tier == result.error.tier == 1
    assert calls == [engine]
    assert len(result.retry_history) == 1
    assert result.retry_history[0].error is result.error
