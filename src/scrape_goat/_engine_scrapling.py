"""Private engine bodies; the public facade owns runtime dependencies."""

from __future__ import annotations

from types import ModuleType
from typing import TYPE_CHECKING, Any

from scrape_goat._browser_worker import engine_error
from scrape_goat._outcome import cleanup_failed, managed, publish

if TYPE_CHECKING:
    from scrapling.engines._browsers._types import StealthSession
    from scrapling.engines.toolbelt.custom import Response

    from scrape_goat.engines import EngineResult


def engine_scrapling(
    facade: ModuleType,
    url: str,
    headless: bool = True,
    timeout: int = 30,
    proxy: str | None = None,
    cookies: list[dict] | None = None,
    user_agent: str = "",
    **__: Any,
) -> EngineResult:
    if not facade.HAS_SCRAPLING or facade.StealthyFetcher is None:
        raise facade.EngineNotAvailableError(
            url=url,
            tier=facade.ENGINE_TIER["scrapling"],
            engine="scrapling",
            message="scrapling is not installed",
        )
    try:
        fetcher = facade.StealthyFetcher
        options: StealthSession = {
            "headless": headless,
            "network_idle": True,
            "solve_cloudflare": True,
            "timeout": timeout * 1000,
            "proxy": proxy,
            # _browser_cookies normalizes the Playwright/Patchright cookie fields.
            "cookies": facade.cast("list[SetCookieParam]", facade._browser_cookies(cookies, url)),
        }
        if user_agent:
            options["useragent"] = user_agent

        def qualify(resp: Response) -> EngineResult:
            cookies_raw: list[dict[str, Any]] = (
                [{"name": k, "value": v} for k, v in resp.cookies.items()]
                if isinstance(resp.cookies, dict)
                else list(resp.cookies or [])
            )
            result: EngineResult = {
                "html": resp.html_content or "",
                "status_code": resp.status,
                "cookies_raw": cookies_raw,
                "user_agent": resp.request_headers.get("user-agent", user_agent),
            }
            facade._validate_response(
                url, "scrapling", result["html"], result["status_code"], resp.headers
            )
            return result

        async def _fetch() -> EngineResult:
            if not managed():
                return qualify(await fetcher.async_fetch(url, **options))
            from scrapling.fetchers import AsyncStealthySession

            session = AsyncStealthySession(**options)
            await session.__aenter__()
            try:
                result = qualify(await session.fetch(url))
                publish({"result": result})
                return result
            except facade.ScrapeError as exc:
                publish({"error": engine_error(exc)})
                raise
            except Exception as exc:
                failure = facade._browser_failure(url, "scrapling", exc)
                publish({"error": engine_error(failure)})
                raise failure from exc
            finally:
                try:
                    await session.__aexit__(None, None, None)
                except Exception:
                    cleanup_failed.set(True)

        return facade.asyncio.run(_fetch())
    except facade.ScrapeError:
        raise
    except Exception as e:
        raise facade._browser_failure(url, "scrapling", e) from e
