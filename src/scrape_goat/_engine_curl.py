"""Private engine bodies; the public facade owns runtime dependencies."""

from __future__ import annotations

from types import ModuleType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scrape_goat.engines import EngineResult


def engine_curl_cffi_cached(
    facade: ModuleType,
    url: str,
    cookies: list[dict] | None = None,
    user_agent: str = "",
    proxy: str | None = None,
    timeout: int = 30,
    **__: Any,
) -> EngineResult:
    if not facade.HAS_CURL_CFFI or facade.curl_requests is None:
        raise facade.EngineNotAvailableError(
            url=url,
            tier=facade.ENGINE_TIER["curl_cffi_cached"],
            engine="curl_cffi_cached",
            message="curl_cffi is not installed",
        )
    sess = None
    try:
        sess = facade.curl_requests.Session()
        if cookies:
            for c in cookies:
                sess.cookies.set(
                    c.get("name", ""),
                    c.get("value", ""),
                    domain=c.get("domain", ""),
                    path=c.get("path", "/"),
                    secure=c.get("secure", False),
                )
        headers = {"User-Agent": user_agent} if user_agent else None

        r = sess.get(url, impersonate="chrome", headers=headers, proxy=proxy, timeout=timeout)

        if r.status_code == 429:
            retry_after = None
            ra = r.headers.get("Retry-After")
            if ra:
                try:
                    retry_after = int(ra)
                except ValueError:
                    pass
            raise facade.RateLimitError(
                url=url,
                tier=facade.ENGINE_TIER["curl_cffi_cached"],
                engine="curl_cffi_cached",
                message=f"429 from {url}",
                status_code=429,
                retry_after=retry_after,
            )

        if not (200 <= r.status_code < 300):
            raise facade.HttpError(
                url=url,
                tier=facade.ENGINE_TIER["curl_cffi_cached"],
                engine="curl_cffi_cached",
                message=f"HTTP {r.status_code} from {url}",
                status_code=r.status_code,
            )

        cookies_raw = facade._extract_curl_cffi_cookies(sess)
        result: EngineResult = {
            "html": r.text,
            "status_code": r.status_code,
            "cookies_raw": cookies_raw,
            "user_agent": user_agent or "",
        }
        if facade._is_cloudflare_block(result["html"], result["status_code"]):
            raise facade.BlockedError(
                url=url,
                tier=facade.ENGINE_TIER["curl_cffi_cached"],
                engine="curl_cffi_cached",
                message="Cloudflare block detected",
                status_code=result["status_code"],
                block_type="cloudflare",
            )
        return result
    except facade.ScrapeError:
        raise  # already typed — re-raise with __cause__ preserved
    except Exception as e:
        raise facade.NetworkError(
            url=url,
            tier=facade.ENGINE_TIER["curl_cffi_cached"],
            engine="curl_cffi_cached",
            message=str(e),
        ) from e
    finally:
        if sess is not None:
            sess.close()


def engine_curl_cffi_fresh(
    facade: ModuleType,
    url: str,
    proxy: str | None = None,
    timeout: int = 30,
    user_agent: str = "",
    **__: Any,
) -> EngineResult:
    if not facade.HAS_CURL_CFFI or facade.curl_requests is None:
        raise facade.EngineNotAvailableError(
            url=url,
            tier=facade.ENGINE_TIER["curl_cffi_fresh"],
            engine="curl_cffi_fresh",
            message="curl_cffi is not installed",
        )
    sess = None
    try:
        sess = facade.curl_requests.Session()
        r = sess.get(
            url,
            impersonate="chrome",
            proxy=proxy,
            timeout=timeout,
            headers={"User-Agent": user_agent} if user_agent else None,
        )

        if r.status_code == 429:
            retry_after = None
            ra = r.headers.get("Retry-After")
            if ra:
                try:
                    retry_after = int(ra)
                except ValueError:
                    pass
            raise facade.RateLimitError(
                url=url,
                tier=facade.ENGINE_TIER["curl_cffi_fresh"],
                engine="curl_cffi_fresh",
                message=f"429 from {url}",
                status_code=429,
                retry_after=retry_after,
            )

        if not (200 <= r.status_code < 300):
            raise facade.HttpError(
                url=url,
                tier=facade.ENGINE_TIER["curl_cffi_fresh"],
                engine="curl_cffi_fresh",
                message=f"HTTP {r.status_code} from {url}",
                status_code=r.status_code,
            )

        cookies_raw = facade._extract_curl_cffi_cookies(sess)
        result: EngineResult = {
            "html": r.text,
            "status_code": r.status_code,
            "cookies_raw": cookies_raw,
            "user_agent": user_agent,
        }
        if facade._is_cloudflare_block(result["html"], result["status_code"]):
            raise facade.BlockedError(
                url=url,
                tier=facade.ENGINE_TIER["curl_cffi_fresh"],
                engine="curl_cffi_fresh",
                message="Cloudflare block detected",
                status_code=result["status_code"],
                block_type="cloudflare",
            )
        return result
    except facade.ScrapeError:
        raise
    except Exception as e:
        raise facade.NetworkError(
            url=url,
            tier=facade.ENGINE_TIER["curl_cffi_fresh"],
            engine="curl_cffi_fresh",
            message=str(e),
        ) from e
    finally:
        if sess is not None:
            sess.close()
