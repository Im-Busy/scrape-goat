"""Request-local HTTP policy. Only _send may issue a request."""

from __future__ import annotations

import http.client
import math
import time
from dataclasses import dataclass, field
from urllib.parse import SplitResult, urljoin, urlsplit

from protego import Protego

from scrape_goat.errors import ScrapeError

USER_AGENT = "scrape-goat"
REDIRECTS = {301, 302, 303, 307, 308}
ROBOTS_LIMIT = 512 * 1024


class FetchPolicyError(ScrapeError):
    """The fetch cannot continue under its outbound policy."""


class RequestBudgetError(FetchPolicyError):
    """The next send or retry would exceed its allowance."""


class RedirectPolicyError(FetchPolicyError):
    """The destination or redirect count violates policy."""


class RobotsUnknownError(FetchPolicyError):
    """Robots permission could not be established."""


class RobotsDeniedError(FetchPolicyError):
    """Robots permission was denied."""


def validate_limits(requests: object, redirects: object, retries: object) -> None:
    """Validate limits without coercing booleans or starting I/O."""
    for name, value, minimum in (
        ("max_requests", requests, 1),
        ("max_redirects", redirects, 0),
        ("max_retries", retries, 0),
    ):
        if value is not None and (type(value) is not int or value < minimum):
            raise ValueError(f"{name} must be an integer >= {minimum}")


def _url(value: str) -> SplitResult:
    if any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in value):
        raise ValueError("Invalid bounded URL")
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Bounded URLs require an HTTP(S) origin without userinfo")
    _ = parsed.port
    return parsed


def _origin(parsed: SplitResult) -> tuple[str, str | None, int]:
    default_port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, parsed.hostname, parsed.port if parsed.port is not None else default_port


@dataclass
class BoundedHTTP:
    """Own one fetch's request, redirect, retry, and robots state."""

    url: str
    timeout: int
    max_requests: int
    max_redirects: int
    max_retries: int
    requests_used: int = 0
    redirects_used: int = 0
    attempts: int = 0
    _last_send: float | None = None
    _delay: float = 0
    _rules: Protego | None = field(default=None, init=False)

    def _error(self, kind: type[FetchPolicyError], message: str) -> FetchPolicyError:
        return kind(url=self.url, tier=0, engine="bounded-http", message=message)

    def _send(self, url: str, *, robots: bool) -> tuple[int, str, str | None]:
        target = _url(url)
        if self.requests_used >= self.max_requests:
            raise self._error(RequestBudgetError, "HTTP request budget exhausted")
        if self._last_send is not None:
            remaining = self._delay - (time.monotonic() - self._last_send)
            if remaining > 0:
                time.sleep(remaining)
        assert target.hostname is not None
        connection = (
            http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
        )(target.hostname, target.port, timeout=self.timeout)
        path = target.path or "/"
        if target.query:
            path += "?" + target.query
        try:
            self.requests_used += 1
            self._last_send = time.monotonic()
            connection.request("GET", path, headers={"User-Agent": USER_AGENT})
            with connection.getresponse() as response:
                location = response.getheader("Location")
                if not 200 <= response.status < 300:
                    return response.status, "", location
                if robots:
                    body = response.read(ROBOTS_LIMIT + 1)
                    if len(body) > ROBOTS_LIMIT:
                        raise self._error(RobotsUnknownError, "robots.txt exceeds its size limit")
                    return response.status, body.decode("utf-8-sig"), location
                encoding = response.headers.get_content_charset() or "utf-8"
                try:
                    body = response.read()
                    return response.status, body.decode(encoding, errors="replace"), location
                except LookupError:
                    return response.status, body.decode("utf-8", errors="replace"), location
        finally:
            connection.close()

    def _follow(self, url: str, *, robots: bool) -> tuple[int, str]:
        while True:
            if not robots and self._rules is not None:
                if not self._rules.can_fetch(url, USER_AGENT):
                    raise self._error(RobotsDeniedError, "robots.txt disallows this path")
            status, body, location = self._send(url, robots=robots)
            if status not in REDIRECTS:
                return status, body
            if location is None or self.redirects_used >= self.max_redirects:
                raise self._error(RedirectPolicyError, "Redirect unavailable under fetch policy")
            try:
                if any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in location):
                    raise ValueError
                destination = urljoin(url, location)
                if _origin(_url(url)) != _origin(_url(destination)):
                    raise ValueError
            except ValueError:
                raise self._error(
                    RedirectPolicyError, "Redirect must match the original origin"
                ) from None
            self.redirects_used += 1
            url = destination

    def authorize(self) -> None:
        """Resolve robots permission using this fetch's own transport."""
        target = _url(self.url)
        try:
            status, body = self._follow(
                target._replace(path="/robots.txt", query="", fragment="").geturl(), robots=True
            )
            if status in {401, 403}:
                raise self._error(RobotsDeniedError, "robots.txt access was denied")
            if status in {404, 410}:
                return
            if status != 200 or "\x00" in body or body.lstrip().startswith("<"):
                raise self._error(RobotsUnknownError, "No usable robots.txt response")
            self._rules = Protego.parse(body)
            delay = self._rules.crawl_delay(USER_AGENT)
            if delay is not None:
                if not math.isfinite(delay) or delay < 0 or delay > self.timeout:
                    raise self._error(RobotsUnknownError, "Crawl delay exceeds the fetch timeout")
                self._delay = delay
            if not self._rules.can_fetch(self.url, USER_AGENT):
                raise self._error(RobotsDeniedError, "robots.txt disallows this path")
        except FetchPolicyError:
            raise
        except (OSError, ValueError, http.client.HTTPException):
            raise self._error(RobotsUnknownError, "Could not establish robots permission") from None

    def fetch(self) -> tuple[int, str]:
        """Fetch one page attempt, checking its retry allowance first."""
        if self.attempts > self.max_retries:
            raise self._error(RequestBudgetError, "HTTP retry budget exhausted")
        self.attempts += 1
        return self._follow(self.url, robots=False)
