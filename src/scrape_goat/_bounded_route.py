"""Translate a bounded HTTP outcome into the router's public result types."""

from __future__ import annotations

import http.client
import time
from typing import TYPE_CHECKING

from scrape_goat._bounded_http import BoundedHTTP, FetchPolicyError, RobotsDeniedError
from scrape_goat.engines import ENGINE_TIER, _validate_response
from scrape_goat.errors import NetworkError, RetryInfo, ScrapeError, ScrapeResultError

if TYPE_CHECKING:
    from scrape_goat.router import ScrapeResult, ScrapeRouter


def get_bounded(
    router: ScrapeRouter, url: str, start_tier: int, start: float
) -> ScrapeResult | ScrapeResultError:
    from scrape_goat.router import ScrapeResult, _parse_result

    policy = BoundedHTTP(
        url,
        router.timeout,
        router.max_requests or 2,
        router.max_redirects or 0,
        router.max_retries or 0,
    )
    try:
        policy.authorize()
    except RobotsDeniedError:
        return ScrapeResult(
            "",
            403,
            "blocked-by-robots",
            blocked_reason="robots.txt disallows this path",
            elapsed_ms=(time.perf_counter() - start) * 1000,
        )
    except FetchPolicyError as exc:
        return ScrapeResultError(error=exc)

    history: list[RetryInfo] = []
    error: ScrapeError | None = None
    for name in ("curl_cffi_cached", "curl_cffi_fresh"):
        tier = ENGINE_TIER[name]
        if not start_tier <= tier <= (router.tier_ceiling or router.max_tier or 2):
            continue
        if name in router.deferred_engines:
            continue
        if history and (
            policy.attempts > policy.max_retries or policy.requests_used >= policy.max_requests
        ):
            break
        before = time.perf_counter()
        try:
            status, body = policy.fetch()
            _validate_response(url, name, body, status)
        except ScrapeError as exc:
            error = exc
        except (OSError, ValueError, http.client.HTTPException):
            error = NetworkError(url, tier, name, "Bounded HTTP request failed")
        else:
            history.append(
                RetryInfo(len(history) + 1, name, tier, None, (time.perf_counter() - before) * 1000)
            )
            return ScrapeResult(
                body,
                status,
                name,
                elapsed_ms=(time.perf_counter() - start) * 1000,
                parsed=_parse_result(body, url),
                retry_history=history,
            )
        history.append(
            RetryInfo(len(history) + 1, name, tier, error, (time.perf_counter() - before) * 1000)
        )
        if isinstance(error, FetchPolicyError):
            break
    return ScrapeResultError(
        error=error, tier=history[-1].tier if history else 0, retry_history=history
    )
