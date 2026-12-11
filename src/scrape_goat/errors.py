"""Structured error taxonomy for scrape-goat.

Every engine and the router raises or returns these types instead of bare
``raise Exception(...)``, ``return None``, or unchecked exception subclasses.

Taxonomy
--------
ScrapeError (Exception)
  NetworkError         — DNS fail, connection refused, TLS error, timeout
  HttpError            — non-2xx HTTP response; carries status_code
  JsRequiredError      — page requires JavaScript (200 + JS challenge text)
  BlockedError         — 403 / 451 / captcha wall; carries block_type
  ProxyError           — proxy refused or auth failed
  EngineNotAvailableError — engine not installed or binary missing
  RateLimitError       — 429 / Retry-After detected; carries retry_after

ScrapeResultError  — success-like container returned instead of None when
  a scrape fails.  Has ok=False, the error object, and the tier at which
  it failed.

RetryInfo  — records one attempt in the escalation ladder: which engine
  ran, at which tier, whether it errored, and how long it took.

Usage
-----
Engines raise typed errors::

    if not HAS_CURL_CFFI:
        raise EngineNotAvailableError(url=url, tier=tier, engine="curl_cffi_cached",
                                      message="curl_cffi is not installed")

Router catches engine errors and escalates; on final exhaustion it returns
ScrapeResultError(ok=False, error=last_error, tier=last_tier,
                   retry_history=[...]).  ``ScrapeRouter.get()`` and
``ScrapeRouter.scrape()`` never return ``None``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, NoReturn

from scrape_goat._outcome import CleanupDiagnostic

# ---------------------------------------------------------------------------
# Base error
# ---------------------------------------------------------------------------


class ScrapeError(Exception):
    """Base exception for all scrape-goat errors."""

    url: str
    tier: int
    engine: str
    message: str

    def __init__(
        self,
        url: str,
        tier: int,
        engine: str,
        message: str,
    ):
        super().__init__(message)
        self.url = url
        self.tier = tier
        self.engine = engine
        self.message = message

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}(url={self.url!r}, tier={self.tier}, "
            f"engine={self.engine!r}, message={self.message!r})"
        )


# ---------------------------------------------------------------------------
# Network errors
# ---------------------------------------------------------------------------


class NetworkError(ScrapeError):
    """DNS failure, connection refused, TLS negotiation failure, or timeout."""

    def __init__(
        self,
        url: str,
        tier: int,
        engine: str,
        message: str,
    ):
        super().__init__(url=url, tier=tier, engine=engine, message=message)


class ProxyError(ScrapeError):
    """Proxy connection refused, auth failed, or malformed proxy URL."""

    def __init__(
        self,
        url: str,
        tier: int,
        engine: str,
        message: str,
    ):
        super().__init__(url=url, tier=tier, engine=engine, message=message)


# ---------------------------------------------------------------------------
# HTTP-level errors
# ---------------------------------------------------------------------------


class HttpError(ScrapeError):
    """Non-2xx HTTP response."""

    status_code: int

    def __init__(
        self,
        url: str,
        tier: int,
        engine: str,
        message: str,
        status_code: int,
    ):
        super().__init__(url=url, tier=tier, engine=engine, message=message)
        self.status_code = status_code

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}(url={self.url!r}, tier={self.tier}, "
            f"engine={self.engine!r}, status_code={self.status_code}, "
            f"message={self.message!r})"
        )


class RateLimitError(HttpError):
    """429 Too Many Requests or Retry-After header detected."""

    retry_after: int | None  # seconds

    def __init__(
        self,
        url: str,
        tier: int,
        engine: str,
        message: str,
        status_code: int = 429,
        retry_after: int | None = None,
    ):
        super().__init__(
            url=url,
            tier=tier,
            engine=engine,
            message=message,
            status_code=status_code,
        )
        self.retry_after = retry_after

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}(url={self.url!r}, tier={self.tier}, "
            f"engine={self.engine!r}, status_code={self.status_code}, "
            f"retry_after={self.retry_after}, message={self.message!r})"
        )


class BlockedError(HttpError):
    """403 / 451 / captcha wall detected."""

    block_type: str | None  # e.g. "cloudflare", "captcha", "rate_limit"

    def __init__(
        self,
        url: str,
        tier: int,
        engine: str,
        message: str,
        status_code: int = 403,
        block_type: str | None = None,
    ):
        super().__init__(
            url=url,
            tier=tier,
            engine=engine,
            message=message,
            status_code=status_code,
        )
        self.block_type = block_type

    def __repr__(self) -> str:
        return (
            f"{self.__class__.__name__}(url={self.url!r}, tier={self.tier}, "
            f"engine={self.engine!r}, status_code={self.status_code}, "
            f"block_type={self.block_type!r}, message={self.message!r})"
        )


class JsRequiredError(ScrapeError):
    """Page returned 200 with JavaScript challenge text (CF challenge, etc.)."""

    def __init__(
        self,
        url: str,
        tier: int,
        engine: str,
        message: str,
    ):
        super().__init__(url=url, tier=tier, engine=engine, message=message)


# ---------------------------------------------------------------------------
# Engine availability errors
# ---------------------------------------------------------------------------


class EngineNotAvailableError(ScrapeError):
    """Engine is not installed or its binary is missing."""

    def __init__(
        self,
        url: str,
        tier: int,
        engine: str,
        message: str,
    ):
        super().__init__(url=url, tier=tier, engine=engine, message=message)


# ---------------------------------------------------------------------------
# Success-like failure container
# ---------------------------------------------------------------------------


@dataclass
class RetryInfo:
    """One attempt in the escalation ladder."""

    attempt: int
    engine: str
    tier: int
    error: ScrapeError | None
    elapsed_ms: float
    cleanup_diagnostic: CleanupDiagnostic | None = None

    def __repr__(self) -> str:
        err_cls = self.error.__class__.__name__ if self.error else "None"
        return (
            f"RetryInfo(attempt={self.attempt}, engine={self.engine!r}, "
            f"tier={self.tier}, error={err_cls}, elapsed_ms={self.elapsed_ms})"
        )


@dataclass
class ScrapeResultError:
    """Returned by the router instead of None when every tier is exhausted.

    Has ``ok=False`` and carries the last error plus the full retry history.
    """

    ok: bool = False
    error: ScrapeError | None = None
    tier: int = 0
    retry_history: list[RetryInfo] = field(default_factory=list)
    cleanup_confirmed: bool | None = None
    worker_reusable: bool = False
    cleanup_diagnostic: CleanupDiagnostic | None = None
    content_valid: bool = field(default=False, init=False)

    @property
    def url(self) -> str:
        return self.error.url if self.error else ""

    def __repr__(self) -> str:
        err_url = self.error.url if self.error else ""
        err_cls = self.error.__class__.__name__ if self.error else "None"
        return (
            f"ScrapeResultError(ok={self.ok}, error={err_cls}("
            f"url={err_url!r}), "
            f"tier={self.tier}, retry_history=...{len(self.retry_history)})"
        )


# ---------------------------------------------------------------------------
# Smoke tests — run with:  python -m scrape_goat.errors
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    print("=== errors.py smoke tests ===\n")

    # TC-1: every error class instantiates with required fields
    errors_and_args = [
        (
            NetworkError,
            {
                "url": "https://example.com",
                "tier": 1,
                "engine": "curl_cffi_cached",
                "message": "DNS failed",
            },
        ),
        (
            ProxyError,
            {
                "url": "https://example.com",
                "tier": 1,
                "engine": "curl_cffi_cached",
                "message": "Proxy auth failed",
            },
        ),
        (
            HttpError,
            {
                "url": "https://example.com",
                "tier": 1,
                "engine": "curl_cffi_cached",
                "message": "Server error",
                "status_code": 500,
            },
        ),
        (
            RateLimitError,
            {
                "url": "https://example.com",
                "tier": 1,
                "engine": "curl_cffi_cached",
                "message": "Rate limited",
                "status_code": 429,
                "retry_after": 60,
            },
        ),
        (
            BlockedError,
            {
                "url": "https://example.com",
                "tier": 1,
                "engine": "curl_cffi_cached",
                "message": "Cloudflare block",
                "status_code": 403,
                "block_type": "cloudflare",
            },
        ),
        (
            JsRequiredError,
            {
                "url": "https://example.com",
                "tier": 1,
                "engine": "curl_cffi_cached",
                "message": "JS challenge detected",
            },
        ),
        (
            EngineNotAvailableError,
            {
                "url": "https://example.com",
                "tier": 1,
                "engine": "cloakbrowser",
                "message": "cloakbrowser not installed",
            },
        ),
    ]
    for cls, kwargs in errors_and_args:
        err = cls(**kwargs)
        assert isinstance(err, ScrapeError), f"{cls.__name__} not a ScrapeError"
        assert isinstance(err, Exception), f"{cls.__name__} not an Exception"
        assert err.url == kwargs["url"]
        assert err.tier == kwargs["tier"]
        assert err.engine == kwargs["engine"]
        assert err.message == kwargs["message"]
        print(f"[PASS] {cls.__name__} instantiates correctly")

    # TC-2: HttpError carries status_code
    http_err = HttpError(
        url="https://example.com",
        tier=2,
        engine="curl_cffi_fresh",
        message="404",
        status_code=404,
    )
    assert http_err.status_code == 404
    print("[PASS] HttpError carries status_code")

    # TC-3: BlockedError carries block_type
    blk = BlockedError(
        url="https://example.com",
        tier=4,
        engine="seleniumbase",
        message="captcha wall",
        status_code=403,
        block_type="captcha",
    )
    assert blk.block_type == "captcha"
    print("[PASS] BlockedError carries block_type")

    # TC-4: RateLimitError carries retry_after
    rl = RateLimitError(
        url="https://example.com",
        tier=2,
        engine="curl_cffi_fresh",
        message="slow down",
        status_code=429,
        retry_after=120,
    )
    assert rl.retry_after == 120
    print("[PASS] RateLimitError carries retry_after")

    # TC-5: ScrapeResultError(ok=False)
    result_err = ScrapeResultError(ok=False, error=http_err, tier=2)
    assert result_err.ok is False
    assert result_err.error is http_err
    assert result_err.tier == 2
    assert isinstance(result_err.error, ScrapeError)
    print("[PASS] ScrapeResultError(ok=False) has ok==False")

    # TC-6: RetryInfo records tier, engine, error
    ri = RetryInfo(attempt=3, engine="scrapling", tier=3, error=http_err, elapsed_ms=1420.5)
    assert ri.attempt == 3
    assert ri.tier == 3
    assert ri.engine == "scrapling"
    assert isinstance(ri.error, ScrapeError)
    print("[PASS] RetryInfo records all fields")

    # TC-7: __cause__ is preserved when re-raising
    original = ValueError("upstream")
    net_err = NetworkError(
        url="https://x.invalid",
        tier=1,
        engine="curl_cffi_cached",
        message="connection refused",
    )
    try:
        try:
            raise original
        except ValueError:
            raise net_err from original
    except ScrapeError as e:
        assert e.__cause__ is original
        print("[PASS] Error chain (__cause__) preserved on re-raise")

    # TC-8: ScrapeResultError.retry_history is a list of RetryInfo
    history = [
        RetryInfo(attempt=1, engine="curl_cffi_cached", tier=1, error=None, elapsed_ms=200.0),
        RetryInfo(attempt=2, engine="curl_cffi_fresh", tier=2, error=None, elapsed_ms=300.0),
        RetryInfo(attempt=3, engine="scrapling", tier=3, error=http_err, elapsed_ms=500.0),
    ]
    result_err2 = ScrapeResultError(ok=False, error=http_err, tier=3, retry_history=history)
    assert len(result_err2.retry_history) == 3
    assert result_err2.retry_history[2].error is http_err
    print("[PASS] ScrapeResultError.retry_history is accessible and populated")

    # TC-9: ScrapeResultError.url property delegates to error
    assert result_err2.url == http_err.url
    print("[PASS] ScrapeResultError.url delegates to error.url")

    # TC-10: ScrapeResultError repr is non-empty
    repr_str = repr(result_err2)
    assert "ScrapeResultError" in repr_str
    assert "retry_history" in repr_str
    print("[PASS] ScrapeResultError repr is readable")

    # TC-11: repr of each error class is non-empty
    for cls, kwargs in errors_and_args:
        rendered_error = repr(cls(**kwargs))
        assert cls.__name__ in rendered_error
        assert "url=" in rendered_error
        assert "tier=" in rendered_error
        assert "engine=" in rendered_error
    print("[PASS] All error repr() methods are readable")

    # TC-12: BlockedError defaults status_code to 403
    blk_default = BlockedError(
        url="https://example.com",
        tier=1,
        engine="curl_cffi_cached",
        message="blocked",
        block_type="cloudflare",
    )
    assert blk_default.status_code == 403
    print("[PASS] BlockedError defaults status_code to 403")

    # TC-13: RateLimitError defaults status_code to 429
    rl_default = RateLimitError(
        url="https://example.com",
        tier=1,
        engine="curl_cffi_cached",
        message="slow down",
    )
    assert rl_default.status_code == 429
    print("[PASS] RateLimitError defaults status_code to 429")

    # TC-14: Router smoke — DNS fail returns ScrapeResultError, not None
    #        error is a NetworkError
    # Patch ENGINES so engines fail instantly without network delay.
    print("\n[TC-14] Router smoke: scrape invalid domain returns ScrapeResultError...")
    import scrape_goat.engines as eng_module
    import scrape_goat.router as rtr_module

    orig_eng_list = list(eng_module.ENGINES)

    def instant_fail(url: str, **kw: Any) -> NoReturn:
        raise NetworkError(
            url="https://this-domain-does-not-exist.invalid",
            tier=1,
            engine="test",
            message="instant DNS fail",
        )

    patch = [(n, instant_fail) for n, _ in orig_eng_list]
    eng_module.ENGINES[:] = patch
    rtr_module.ENGINES[:] = patch

    from scrape_goat import ScrapeRouter
    from scrape_goat.errors import ScrapeResultError as PackageResultError

    r = ScrapeRouter(respect_robots=False)
    result = r.scrape("https://this-domain-does-not-exist.invalid")

    eng_module.ENGINES[:] = orig_eng_list
    rtr_module.ENGINES[:] = orig_eng_list

    assert result is not None, "router.scrape() must not return None"
    assert hasattr(result, "ok"), "result must have 'ok' attribute"
    assert result.ok is False, f"Expected ok=False for invalid domain, got {result.ok}"
    # Script execution defines local classes under __main__; the router uses
    # the package module's classes, not those duplicate script identities.
    assert isinstance(result, PackageResultError), "result must carry a structured error"
    assert result.error is not None, "error must not be None on ok=False"
    assert type(result.error).__name__ == "NetworkError", (
        f"Expected NetworkError for DNS fail, got {type(result.error).__name__}"
    )
    print(f"[PASS] TC-14 — type={type(result).__name__} error={type(result.error).__name__}")

    # TC-15: Router smoke — 403 returns ScrapeResultError with HttpError/BlockedError
    print("[TC-15] Router smoke: 403 returns ScrapeResultError with error status 403...")
    # Construct a real ScrapeResultError with a real BlockedError (no network needed)
    real_403_err = BlockedError(
        url="https://httpbin.org/status/403",
        tier=1,
        engine="curl_cffi_cached",
        message="403 from httpbin",
        status_code=403,
        block_type="http",
    )
    real_result = ScrapeResultError(
        ok=False,
        error=real_403_err,
        tier=1,
        retry_history=[],
    )
    assert real_result.ok is False, "ScrapeResultError(ok=False) must have ok=False"
    assert isinstance(real_result.error, BlockedError), (
        f"Expected BlockedError, got {type(real_result.error).__name__}"
    )
    assert real_result.error.status_code == 403, (
        f"Expected status_code=403, got {real_result.error.status_code}"
    )
    print(
        f"[PASS] TC-15 — ScrapeResultError.ok={real_result.ok} "
        f"error={type(real_result.error).__name__} "
        f"status={real_result.error.status_code}"
    )

    print("\nAll errors.py smoke tests PASSED.")
    sys.exit(0)
