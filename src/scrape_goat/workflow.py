"""Opt-in, content-validated provider switching with explicit future retests."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Protocol
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from scrape_goat._browser_worker import BrowserOutcome, run_browser
from scrape_goat._outcome import CleanupDiagnostic, cleanup_failed, close_browser, publish

RETEST_NOTE = "Test again if necessary in the future"
STOP_STATUSES = frozenset({400, 401, 403, 404, 405, 410, 429, 451})


@dataclass(frozen=True)
class FetchPage:
    body: str
    status: int
    url: str
    content_type: str = "text/html"
    visible_text: str | None = None
    cleanup_confirmed: bool | None = None
    cleanup_diagnostic: CleanupDiagnostic | None = None


class Provider(Protocol):
    name: str

    def fetch(self, url: str, *, timeout: float, selector: str | None) -> FetchPage: ...


@dataclass(frozen=True)
class RetestCandidate:
    provider: str
    reason: str
    recommendation: str = RETEST_NOTE


@dataclass
class WorkflowResult:
    ok: bool = False
    provider: str | None = None
    page: FetchPage | None = None
    reason: str = ""
    attempted: list[str] = field(default_factory=list)
    retest_later: list[RetestCandidate] = field(default_factory=list)
    terminal: bool = False
    cleanup_confirmed: bool | None = None
    worker_reusable: bool = False
    cleanup_diagnostic: CleanupDiagnostic | None = None

    @property
    def content_valid(self) -> bool:
        return self.ok


class _BrowserFetchError(RuntimeError):
    def __init__(self, outcome: BrowserOutcome) -> None:
        self.outcome = outcome
        super().__init__("Browser did not return usable content")


def _validate_url(url: str) -> None:
    parsed = urlparse(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(c.isspace() for c in url)
    ):
        raise ValueError("Expected an absolute HTTP(S) URL without credentials")
    _ = parsed.port


def _accept(page: FetchPage, expected_text: str, selector: str | None) -> tuple[bool, str]:
    if page.status in STOP_STATUSES:
        return False, f"HTTP {page.status}: stop rather than bypass or repeat"
    if not 200 <= page.status < 300:
        return False, f"HTTP {page.status}"
    if not page.body.strip():
        return False, "Empty response"
    if "json" in page.content_type.lower():
        try:
            json.loads(page.body)
        except ValueError:
            return False, "Invalid JSON"
        visible = page.body
        if selector:
            return False, "HTML selector required, but response is JSON"
    else:
        soup = BeautifulSoup(page.body, "html.parser")
        title = soup.title.get_text(" ", strip=True).lower() if soup.title else ""
        if title.startswith(("just a moment", "verify you are human")) or any(
            "window._cf_chl_opt" in script.get_text() for script in soup.find_all("script")
        ):
            return False, "Access challenge: stop rather than bypass"
        if selector and not soup.select(selector):
            return False, f"Missing required selector: {selector}"
        for node in soup.select("script, style, template, noscript"):
            node.decompose()
        visible = (
            page.visible_text if page.visible_text is not None else soup.get_text(" ", strip=True)
        )
    if not visible.strip():
        return False, "No visible content"
    if expected_text and expected_text not in visible:
        return False, "Missing expected visible content"
    return True, ""


class FetchWorkflow:
    """Each provider is tried at most once; inactive methods remain listed for retest."""

    def __init__(
        self, providers: Sequence[Provider], *, deferred: dict[str, str] | None = None
    ) -> None:
        self.providers = tuple(providers)
        names = [p.name for p in providers]
        if len(names) != len(set(names)):
            raise ValueError("Provider names must be unique")
        self.deferred = dict(deferred or {})
        if set(self.deferred) - set(names):
            raise ValueError("Deferred providers must be registered")

    def active_plan(self) -> list[str]:
        return [p.name for p in self.providers if p.name not in self.deferred]

    def fetch(
        self,
        url: str,
        *,
        expected_text: str = "",
        selector: str | None = None,
        timeout: float = 10.0,
    ) -> WorkflowResult:
        _validate_url(url)
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        result = WorkflowResult(
            retest_later=[RetestCandidate(name, reason) for name, reason in self.deferred.items()]
        )
        for provider in self.providers:
            if provider.name in self.deferred:
                continue
            result.attempted.append(provider.name)
            try:
                page = provider.fetch(url, timeout=timeout, selector=selector)
                _validate_url(page.url)
                accepted, reason = _accept(page, expected_text, selector)
            except _BrowserFetchError as error:
                result.cleanup_confirmed = error.outcome.cleanup_confirmed
                result.cleanup_diagnostic = error.outcome.cleanup_diagnostic
                result.retest_later.append(RetestCandidate(provider.name, str(error)))
                if result.cleanup_confirmed is False:
                    result.reason, result.terminal = str(error), True
                    return result
                continue
            except Exception as error:
                # Do not leak URLs, credentials or SDK payloads into diagnostic records.
                reason = f"Provider failed: {type(error).__name__}"
                result.retest_later.append(RetestCandidate(provider.name, reason))
                continue
            result.page = page
            result.cleanup_confirmed = page.cleanup_confirmed
            result.cleanup_diagnostic = page.cleanup_diagnostic
            if accepted:
                result.ok, result.provider, result.reason = True, provider.name, ""
                return result
            result.reason = reason
            result.retest_later.append(RetestCandidate(provider.name, reason))
            if (
                page.cleanup_confirmed is False
                or page.status in STOP_STATUSES
                or reason.startswith("Access challenge:")
            ):
                result.terminal = True
                return result
        if not result.reason:
            result.reason = (
                "No validated provider succeeded; failed methods are deferred for retest"
            )
        return result


class HTTPXProvider:
    name = "httpx"

    def fetch(self, url: str, *, timeout: float, selector: str | None) -> FetchPage:
        import httpx

        with httpx.Client(
            timeout=timeout, follow_redirects=True, max_redirects=5, trust_env=False
        ) as client:
            response = client.get(url)
            return FetchPage(
                response.text,
                response.status_code,
                str(response.url),
                response.headers.get("Content-Type", ""),
            )


class RequestsProvider:
    name = "requests"

    def fetch(self, url: str, *, timeout: float, selector: str | None) -> FetchPage:
        import requests

        with requests.Session() as client:
            client.trust_env = False
            client.max_redirects = 5
            response = client.get(url, timeout=timeout)
            return FetchPage(
                response.text,
                response.status_code,
                response.url,
                response.headers.get("Content-Type", ""),
            )


class PlaywrightProvider:
    """Fresh isolated browser; no stored profile, stealth or challenge solving."""

    def __init__(self, *, channel: str | None = None) -> None:
        self.channel = channel
        self.name = f"playwright-{channel or 'chromium'}"

    def fetch(self, url: str, *, timeout: float, selector: str | None) -> FetchPage:
        outcome = run_browser(
            "workflow-playwright",
            {"url": url, "timeout": timeout, "selector": selector, "channel": self.channel},
            timeout * 3 + 15,
        )
        if "error" in outcome.payload:
            raise _BrowserFetchError(outcome)
        return FetchPage(
            **outcome.payload["result"],
            cleanup_confirmed=outcome.cleanup_confirmed,
            cleanup_diagnostic=outcome.cleanup_diagnostic,
        )


def _fetch_playwright_page(
    url: str, timeout: float, selector: str | None, channel: str | None
) -> dict[str, object]:
    from playwright.sync_api import sync_playwright

    captured = False
    page_error: Exception | None = None
    try:
        with sync_playwright() as runtime:
            browser = (
                runtime.chromium.launch(headless=True, channel=channel)
                if channel
                else runtime.chromium.launch(headless=True)
            )
            try:
                with browser.new_context() as context:
                    try:
                        page = context.new_page()
                        response = page.goto(
                            url, wait_until="domcontentloaded", timeout=timeout * 1000
                        )
                        if response is None:
                            raise RuntimeError("Navigation produced no HTTP response")
                        if selector and 200 <= response.status < 300:
                            page.locator(selector).first.wait_for(
                                state="visible", timeout=timeout * 1000
                            )
                        result = asdict(
                            FetchPage(
                                page.content(),
                                response.status,
                                page.url,
                                response.headers.get("content-type", ""),
                                page.locator("body").inner_text(timeout=timeout * 1000),
                            )
                        )
                    except Exception as exc:
                        page_error = exc
                        publish({"error": {"type": "NetworkError"}})
                        captured = True
                        raise
                    result.pop("cleanup_confirmed")
                    result.pop("cleanup_diagnostic")
                    publish({"result": result})
                    captured = True
                    return result
            finally:
                close_browser(browser.close)
    except Exception as exc:
        if captured and exc is not page_error:
            cleanup_failed.set(True)
        raise


def web_workflow(*, browser_channel: str | None = None) -> FetchWorkflow:
    """Plain HTTP first, rendered Chromium next; Edge stays out of active setup."""
    return FetchWorkflow(
        [
            HTTPXProvider(),
            RequestsProvider(),
            PlaywrightProvider(channel=browser_channel),
        ]
    )
