"""Private engine bodies; the public facade owns runtime dependencies."""

from __future__ import annotations

from types import ModuleType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from scrape_goat.engines import EngineResult


def engine_byparr(
    facade: ModuleType,
    url: str,
    byparr_url: str = "http://localhost:8191/v1",
    timeout: int = 70,
    proxy: str | None = None,
    **__: Any,
) -> EngineResult:
    """Fetch through Byparr; never label a curl fallback as a Byparr success."""
    if not facade.HAS_REQUESTS or facade.requests is None:
        raise facade.EngineNotAvailableError(
            url=url,
            tier=facade.ENGINE_TIER["byparr"],
            engine="byparr",
            message="requests is not installed",
        )

    try:
        payload: dict[str, Any] = {"cmd": "request.get", "url": url, "maxTimeout": timeout * 1000}
        if proxy:
            payload["proxy"] = {"url": proxy}
        response_timeout = timeout + facade.BYPARR_RESPONSE_GRACE_SECONDS
        resp = facade.requests.post(
            byparr_url,
            json=payload,
            # Byparr's browser startup can take longer than the navigation
            # timeout sent in maxTimeout. Keep the HTTP wait bounded while
            # allowing the sidecar to start and return its response.
            timeout=response_timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") != "ok":
            message = f"Byparr service error: {data.get('message', 'non-ok response')}"
            raise facade.NetworkError(url=url, tier=6, engine="byparr", message=message)
        sol = data.get("solution", {})
        result: EngineResult = {
            "html": sol.get("response", ""),
            "status_code": sol.get("status", 0),
            "cookies_raw": sol.get("cookies", []),
            "user_agent": sol.get("userAgent", ""),
        }
        facade._validate_response(
            url, "byparr", result["html"], result["status_code"], sol.get("headers")
        )
        return result
    except facade.ScrapeError:
        raise
    except Exception as e:
        raise facade.NetworkError(
            url=url,
            tier=facade.ENGINE_TIER["byparr"],
            engine="byparr",
            message=str(e),
        ) from e
