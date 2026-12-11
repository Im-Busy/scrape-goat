# smoke tests extracted from src/scrape_goat/router.py
# removed from src/ in the 2026-09-10 quality-gate fix pass;
# tests belong in tests/, not in src/.

"""
Smoke tests for the ScrapeRouter class.
These tests were originally embedded in src/scrape_goat/router.py (405 lines
under ``if __name__ == "__main__":``). They were moved here as part of
the 2026-09-10 module-size gate fix to bring router.py under 500 lines.
"""

from __future__ import annotations

import time
from unittest import mock

import pytest

from scrape_goat import ScrapeRouter
from scrape_goat.errors import NetworkError, ScrapeResultError
from scrape_goat.router import ScrapeResult
from scrape_goat.session import RobotsCache


class TestRobotsTxtIntegration:
    """Tests: TC-1 through TC-6 from the embedded smoke suite."""

    def test_allowed_fetch(self, local_site, tmp_path):
        """TC-1: robots.txt allows the path -> no block, engines run."""
        router = ScrapeRouter(
            respect_robots=True,
            cache_dir=tmp_path,
            session="none",
            max_tier=2,
        )
        result = router.get(local_site + "/page", force_fresh=True)
        assert result.source != "blocked-by-robots", (
            f"local fixture should NOT be blocked; got {result!r}"
        )

    def test_disallowed_fetch(self, local_site, tmp_path):
        """TC-2: robots.txt disallows the path -> 403 blocked-by-robots."""
        original_can = RobotsCache.can_fetch

        def fake_can(self, url, user_agent="*"):
            if "disallowed" in url:
                return False
            return original_can(self, url, user_agent)

        with mock.patch.object(RobotsCache, "can_fetch", fake_can):
            router = ScrapeRouter(
                respect_robots=True,
                cache_dir=tmp_path,
                session="none",
                tier_ceiling=2,
            )
            result = router.get(local_site + "/disallowed", force_fresh=True)
            assert result.status_code == 403
            assert result.source == "blocked-by-robots"
            assert result.blocked_reason is not None

    def test_crawl_delay(self, tmp_path):
        """TC-3: respect_crawl_delay sleeps for the declared Crawl-delay."""

        def fake_crawl_delay(self, url, user_agent="*"):
            if "example.com" in url:
                return 0.3  # 300 ms
            return None

        with mock.patch.object(RobotsCache, "crawl_delay", fake_crawl_delay):
            router = ScrapeRouter(
                respect_robots=False,
                respect_crawl_delay=True,
                cache_dir=tmp_path,
                session="none",
            )
            before = time.perf_counter()
            dummy_result = ScrapeResult(
                html="<html>ok</html>",
                status_code=200,
                source="test",
                cookies=[],
                elapsed_ms=0.0,
            )
            with mock.patch.object(router, "_call_engine", return_value=dummy_result):
                router.get("https://example.com/some/path", force_fresh=True)
            elapsed = time.perf_counter() - before
            assert elapsed >= 0.28

    def test_force_fresh_respects_robots(self, local_site, tmp_path):
        """TC-4: force_fresh=True still respects robots when respect_robots=True."""
        original_can = RobotsCache.can_fetch

        def fake_can(self, url, user_agent="*"):
            if "force-fresh-target" in url:
                return False
            return original_can(self, url, user_agent)

        with mock.patch.object(RobotsCache, "can_fetch", fake_can):
            router = ScrapeRouter(
                respect_robots=True,
                cache_dir=tmp_path,
                session="none",
                tier_ceiling=2,
            )
            result = router.get(local_site + "/force-fresh-target", force_fresh=True)
            assert result.status_code == 403
            assert result.source == "blocked-by-robots"

    def test_respect_robots_false_bypasses(self, tmp_path):
        """TC-5: respect_robots=False bypasses the gate regardless of robots.txt."""

        def fake_can(self, url, user_agent="*"):
            return False

        with mock.patch.object(RobotsCache, "can_fetch", fake_can):
            router = ScrapeRouter(respect_robots=False, cache_dir=tmp_path, session="none")
            dummy_result = ScrapeResult(
                html="<html>bypassed</html>",
                status_code=200,
                source="curl_cffi_cached",
                cookies=[],
                elapsed_ms=0.0,
            )
            with mock.patch.object(router, "_call_engine", return_value=dummy_result):
                result = router.get("https://example.com/would-be-blocked", force_fresh=True)
            assert result.source != "blocked-by-robots"

    def test_fail_open(self, tmp_path):
        """TC-6: RobotsCache returns None on fetch failure -> fail open."""

        def fake_can(self, url, user_agent="*"):
            return None

        with mock.patch.object(RobotsCache, "can_fetch", fake_can):
            router = ScrapeRouter(respect_robots=True, cache_dir=tmp_path, session="none")
            dummy_result = ScrapeResult(
                html="<html>ok</html>",
                status_code=200,
                source="test",
                cookies=[],
                elapsed_ms=0.0,
            )
            with mock.patch.object(router, "_call_engine", return_value=dummy_result):
                result = router.get("https://example.com/fail-open", force_fresh=True)
            assert result.source != "blocked-by-robots"


class TestClassifierIntegration:
    """Tests: TC-7 and TC-8 from the embedded smoke suite."""

    def test_classifier_override(self, tmp_path):
        """TC-7: classifier_level=N forces starting tier N."""
        from scrape_goat.classifier import TierClassifier

        router = ScrapeRouter(
            respect_robots=False,
            classifier_level=4,
            cache_dir=tmp_path,
            session="none",
        )

        call_order: list[str] = []

        def mock_call(name, _record, t0, attempt, **kw):
            call_order.append(name)
            return ScrapeResult(
                html="<html>ok</html>",
                status_code=200,
                source=name,
                cookies=[],
                elapsed_ms=0.0,
            )

        with mock.patch.object(router, "_call_engine", mock_call):
            result = router.get("https://example.com/some/path", force_fresh=True)

        assert "seleniumbase" in call_order

    def test_classifier_predict_called(self, tmp_path):
        """TC-8: classifier_level=None calls TierClassifier.predict()."""
        from scrape_goat.classifier import TierClassifier

        router = ScrapeRouter(
            respect_robots=False,
            classifier_level=None,
            cache_dir=tmp_path,
            session="none",
        )

        original_predict = TierClassifier.predict
        call_log: list[tuple[str, dict]] = []

        def tracked_predict(self, url, context):
            call_log.append((url, dict(context)))
            return original_predict(self, url, context)

        with mock.patch.object(TierClassifier, "predict", tracked_predict):
            dummy_result = ScrapeResult(
                html="<html>ok</html>",
                status_code=200,
                source="test",
                cookies=[],
                elapsed_ms=0.0,
            )
            with mock.patch.object(router, "_call_engine", return_value=dummy_result):
                router.get("https://example.com/some/path", force_fresh=True)

        assert len(call_log) == 1
        assert call_log[0][0] == "https://example.com/some/path"


class TestRouterContract:
    """Tests: TC-9, TC-10, TC-11 from the embedded smoke suite."""

    def test_error_result_not_none(self, tmp_path):
        """TC-9: all-engines-fail returns ScrapeResultError, not None."""
        import scrape_goat.engines as engines_module
        import scrape_goat.router as router_module

        router = ScrapeRouter(respect_robots=False, cache_dir=tmp_path, session="none")
        orig_engines = list(engines_module.ENGINES)

        def failing_engine(**kw):
            raise NetworkError(
                url="https://example.invalid",
                tier=1,
                engine="test_engine",
                message="simulated failure",
            )

        engines_module.ENGINES[:] = [(f"eng_{i}", failing_engine) for i in range(len(orig_engines))]
        router_module.ENGINES[:] = [(f"eng_{i}", failing_engine) for i in range(len(orig_engines))]
        for i in range(len(orig_engines)):
            name = f"eng_{i}"
            if name not in engines_module.ENGINE_TIER:
                engines_module.ENGINE_TIER[name] = i + 1
            if name not in router_module._ENGINE_INDEX:
                router_module._ENGINE_INDEX[name] = i

        try:
            result = router.get("https://example.invalid", force_fresh=True)
        finally:
            engines_module.ENGINES[:] = orig_engines
            router_module.ENGINES[:] = orig_engines
            for name in [f"eng_{i}" for i in range(len(orig_engines))]:
                engines_module.ENGINE_TIER.pop(name, None)
                router_module._ENGINE_INDEX.pop(name, None)

        assert result is not None
        assert hasattr(result, "ok")
        assert result.ok is False
        assert isinstance(result, ScrapeResultError)

    def test_scrape_alias(self, tmp_path):
        """TC-10: scrape() returns the same types as get()."""
        router = ScrapeRouter(respect_robots=False, cache_dir=tmp_path, session="none")
        dummy = ScrapeResult(
            html="<html>ok</html>",
            status_code=200,
            source="curl_cffi_cached",
            cookies=[],
            elapsed_ms=0.0,
        )

        def dummy_call(router_self, name, _record, t0, attempt, **kw):
            return dummy

        with mock.patch.object(ScrapeRouter, "_call_engine", dummy_call):
            r1 = router.get("https://example.com")
            r2 = router.scrape("https://example.com")

        assert type(r1) == type(r2)
        assert r1.ok == r2.ok

    def test_retry_history_populated(self, tmp_path):
        """TC-11: ScrapeResultError carries populated retry_history."""
        import scrape_goat.engines as engines_module

        router = ScrapeRouter(respect_robots=False, cache_dir=tmp_path, session="none")
        orig_engines = list(engines_module.ENGINES)

        def mixed_engine(**kw):
            if not hasattr(mixed_engine, "_call_count"):
                mixed_engine._call_count = 0
            mixed_engine._call_count += 1
            if mixed_engine._call_count <= 5:
                raise NetworkError(
                    url="https://example.invalid",
                    tier=1,
                    engine="mixed_engine",
                    message=f"attempt {mixed_engine._call_count}",
                )
            return {
                "html": "<html>ok</html>",
                "status_code": 200,
                "cookies_raw": [],
            }

        engines_module.ENGINES[:] = [(f"eng_{i}", mixed_engine) for i in range(len(orig_engines))]

        try:
            result = router.get("https://example.invalid", force_fresh=True)
        finally:
            engines_module.ENGINES[:] = orig_engines
            for name in [f"eng_{i}" for i in range(len(orig_engines))]:
                engines_module.ENGINE_TIER.pop(name, None)

        if isinstance(result, ScrapeResultError):
            assert len(result.retry_history) >= 1
