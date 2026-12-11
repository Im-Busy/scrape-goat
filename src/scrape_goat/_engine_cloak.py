"""Private engine bodies; the public facade owns runtime dependencies."""

from __future__ import annotations

from types import ModuleType
from typing import TYPE_CHECKING, Any

from scrape_goat._browser_worker import engine_error
from scrape_goat._outcome import close_browser, publish

if TYPE_CHECKING:
    from scrape_goat.engines import EngineResult


def engine_cloakbrowser(
    facade: ModuleType,
    url: str,
    headless: bool = True,
    timeout: int = 30,
    proxy: str | None = None,
    headers: dict | None = None,
    cookies: list[dict] | None = None,
    user_agent: str = "",
    stealth: bool = True,
    **__: Any,
) -> EngineResult:
    """Tier 5: CloakBrowser stealth Chromium.

    CloakBrowser is a drop-in Playwright replacement backed by a
    custom Chromium binary with 70+ source-level fingerprint patches.
    No JS injection needed — ``navigator.webdriver``, canvas, WebGL,
    WebRTC, and automation signals are patched in C++.

    Config fields supported:
        headless  : run headless (default True)
        timeout   : navigation timeout in seconds (default 30)
        proxy     : HTTP/SOCKS5 proxy URL, e.g.  http://user:pass@host:port
        headers   : extra HTTP headers as dict
        cookies   : list of {name, value} dicts to set before navigation
        stealth   : enable stealth mode (default True; CloakBrowser is always
                    stealthy, this flag is kept for API compatibility)

    Raises EngineNotAvailableError if CloakBrowser is not installed.
    Raises NetworkError on browser / navigation failures.
    """
    if not facade.HAS_CLOAKBROWSER:
        raise facade.EngineNotAvailableError(
            url=url,
            tier=facade.ENGINE_TIER["cloakbrowser"],
            engine="cloakbrowser",
            message=facade.CLOAKBROWSER_INSTALL_MSG,
        )
    browser = None
    try:
        launch_kwargs: dict[str, Any] = {"headless": headless}
        if proxy:
            launch_kwargs["proxy"] = proxy
        browser = facade._cloakbrowser_launch(**launch_kwargs)
        page = browser.new_page(**({"user_agent": user_agent} if user_agent else {}))
        if headers:
            page.set_extra_http_headers(headers)
        if cookies:
            page.context.add_cookies(facade._browser_cookies(cookies, url))
        response = page.goto(url, wait_until="networkidle", timeout=timeout * 1000)
        html = page.content()
        status = response.status if response is not None else 0
        facade._validate_response(
            url, "cloakbrowser", html, status, response.headers if response is not None else {}
        )
        page_cookies = page.context.cookies()
        cookies_raw = list(page_cookies)
        result: EngineResult = {
            "html": html,
            "status_code": status,
            "cookies_raw": cookies_raw,
            "user_agent": page.evaluate("navigator.userAgent") or "",
        }
        publish({"result": result})
        return result
    except facade.ScrapeError as exc:
        publish({"error": engine_error(exc)})
        raise
    except ImportError as e:
        failure = facade.EngineNotAvailableError(
            url=url,
            tier=facade.ENGINE_TIER["cloakbrowser"],
            engine="cloakbrowser",
            message=f"{facade.CLOAKBROWSER_INSTALL_MSG}  Direct import failed: {e}",
        )
        publish({"error": engine_error(failure)})
        raise failure from e
    except Exception as e:
        failure = facade._browser_failure(url, "cloakbrowser", e)
        publish({"error": engine_error(failure)})
        raise failure from e
    finally:
        if browser:
            close_browser(browser.close)
