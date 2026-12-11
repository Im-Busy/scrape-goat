"""Private engine bodies; the public facade owns runtime dependencies."""

from __future__ import annotations

from types import ModuleType
from typing import TYPE_CHECKING, Any

from scrape_goat._browser_worker import engine_error
from scrape_goat._outcome import close_browser, publish

if TYPE_CHECKING:
    from scrape_goat.engines import EngineResult


def engine_seleniumbase(
    facade: ModuleType,
    url: str,
    timeout: int = 30,
    headless: bool = True,
    proxy: str | None = None,
    user_agent: str = "",
    **__: Any,
) -> EngineResult:
    if not facade.HAS_SELENIUMBASE:
        raise facade.EngineNotAvailableError(
            url=url,
            tier=facade.ENGINE_TIER["seleniumbase"],
            engine="seleniumbase",
            message="seleniumbase is not installed",
        )
    driver = None
    try:
        # SeleniumBase prints driver diagnostics; keep CLI/MCP stdout machine-readable.
        with facade._SELENIUMBASE_STARTUP_LOCK, facade.redirect_stdout(facade.sys.stderr):
            driver = facade.Driver(
                uc=True, headless=headless, browser="chrome", proxy=proxy, agent=user_agent or None
            )
        driver.set_page_load_timeout(timeout)
        driver.get(url)
        deadline = facade.time.monotonic() + timeout
        while "Just a moment" in driver.title and facade.time.monotonic() < deadline:
            facade.time.sleep(min(0.25, max(0, deadline - facade.time.monotonic())))
        html = driver.page_source
        # Modern Chromium exposes the navigation status through Navigation Timing.
        status = driver.execute_script(
            "return performance.getEntriesByType('navigation')[0]?.responseStatus || 0;"
        )
        if not isinstance(status, int) or status < 100:
            raise facade.NetworkError(
                url=url,
                tier=4,
                engine="seleniumbase",
                message="Browser did not expose the navigation HTTP status",
            )
        facade._validate_response(url, "seleniumbase", html, status)
        cookies_raw = driver.get_cookies()
        user_agent = driver.execute_script("return navigator.userAgent;")
        result: EngineResult = {
            "html": html,
            "status_code": status,
            "cookies_raw": cookies_raw,
            "user_agent": user_agent,
        }
        publish({"result": result})
        return result
    except facade.ScrapeError as exc:
        publish({"error": engine_error(exc)})
        raise
    except Exception as e:
        failure = facade._browser_failure(url, "seleniumbase", e)
        publish({"error": engine_error(failure)})
        raise failure from e
    finally:
        if driver:
            close_browser(driver.quit)
