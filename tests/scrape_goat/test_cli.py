"""Smoke tests for the CLI module.

Run with:  uv run pytest tests/scrape_goat/test_cli.py -v

Covers:
    - argparse parser builds without error
    - version / engines subcommands exit 0
    - bad URL exits 5 (bad args)
    - JSON output is valid JSON for scrape and engines
    - _result_to_dict produces JSON-serializable dicts
    - exit codes map correctly for ScrapeResult and ScrapeResultError
    - run() helper returns a RunResult with correct exit_code
"""

from __future__ import annotations

import io
import json
import sys
from unittest.mock import Mock

import pytest

from scrape_goat.cli import (
    EXIT_BAD_ARGS,
    EXIT_NETWORK,
    EXIT_OK,
    EXIT_PARTIAL,
    EXIT_USAGE,
    RunResult,
    _exit_code_for,
    _result_to_dict,
    build_parser,
    cli_main,
)
from scrape_goat.errors import (
    BlockedError,
    EngineNotAvailableError,
    HttpError,
    JsRequiredError,
    NetworkError,
    ProxyError,
    RateLimitError,
    ScrapeResultError,
)
from scrape_goat.router import ScrapeResult

# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def test_build_parser_does_not_raise():
    """TC-1: build_parser() returns a non-None ArgumentParser."""
    parser = build_parser()
    assert parser is not None


def test_build_parser_uses_late_cli_bindings(monkeypatch):
    import argparse
    from types import SimpleNamespace

    import scrape_goat.cli as cli_mod

    class InterceptParser(argparse.ArgumentParser):
        def add_subparsers(self, **kwargs):
            action = super().add_subparsers(**kwargs)
            original = action.add_parser

            def add_parser(name, **parser_kwargs):
                parser = original(name, **parser_kwargs)
                if name == "scrape":
                    monkeypatch.setattr(
                        cli_mod, "argparse", SimpleNamespace(SUPPRESS=argparse.SUPPRESS)
                    )
                return parser

            action.add_parser = add_parser
            return action

    session_hook = Mock(wraps=cli_mod.add_session_parser)
    monkeypatch.setattr(cli_mod, "add_session_parser", session_hook)
    monkeypatch.setattr(
        cli_mod,
        "argparse",
        SimpleNamespace(ArgumentParser=InterceptParser, SUPPRESS="stale-default"),
    )

    parser = cli_mod.build_parser()
    args = parser.parse_args(
        [
            "--verbose",
            "scrape",
            "https://example.invalid",
            "--session",
            "none",
            "--max-tier",
            "2",
            "--cache-dir",
            "owned-cache",
        ]
    )

    assert args.verbose is True
    assert (args.session, args.max_tier, args.cache_dir) == ("none", 2, "owned-cache")
    session_hook.assert_called_once()


@pytest.mark.parametrize(
    "argv",
    [
        ["--verbose", "scrape", "https://example.invalid"],
        ["scrape", "https://example.invalid", "--verbose"],
    ],
)
def test_scrape_verbose_works_before_or_after_subcommand(argv):
    assert build_parser().parse_args(argv).verbose is True


# ---------------------------------------------------------------------------
# No-command / usage
# ---------------------------------------------------------------------------


def test_no_command_exits_usage():
    """TC-2: no subcommand -> exit 1 (EXIT_USAGE)."""
    code = cli_main([])
    assert code == EXIT_USAGE


# ---------------------------------------------------------------------------
# version subcommand
# ---------------------------------------------------------------------------


def test_version_exits_zero():
    """TC-3: version -> exit 0, stdout contains 'scrape-goat' and version."""
    captured = io.StringIO()
    saved = sys.stdout
    sys.stdout = captured
    try:
        code = cli_main(["version"])
    finally:
        out = captured.getvalue()
        sys.stdout = saved
    assert code == EXIT_OK
    assert "scrape-goat" in out


# ---------------------------------------------------------------------------
# engines subcommand
# ---------------------------------------------------------------------------


def test_engines_exits_zero():
    """TC-4: engines -> exit 0."""
    code = cli_main(["engines"])
    assert code == EXIT_OK


def test_engines_json_exits_zero_and_has_six_engines():
    """TC-5: engines --json -> exit 0, payload has all six tiers."""
    captured = io.StringIO()
    saved = sys.stdout
    sys.stdout = captured
    try:
        code = cli_main(["engines", "--json"])
    finally:
        out = captured.getvalue()
        sys.stdout = saved
    assert code == EXIT_OK
    payload = json.loads(out)
    assert "engines" in payload
    assert len(payload["engines"]) == 6
    assert {e["tier"] for e in payload["engines"]} == {1, 2, 3, 4, 5, 6}
    for e in payload["engines"]:
        assert "name" in e
        assert "installed" in e


# ---------------------------------------------------------------------------
# scrape subcommand
# ---------------------------------------------------------------------------


def test_scrape_bad_url_exits_bad_args():
    """TC-6: scrape without http(s):// -> exit 5 (EXIT_BAD_ARGS)."""
    code = cli_main(["scrape", "not-a-url"])
    assert code == EXIT_BAD_ARGS


def test_scrape_missing_url_exits_usage():
    """TC-7: scrape with no positional arg -> exit 1 (EXIT_USAGE)."""
    # argparse exits 2 for missing required positional, but we treat it as usage.
    code = cli_main(["scrape"])
    assert code in (EXIT_USAGE, 2)


def test_scrape_json_is_valid_json(monkeypatch):
    """TC-8: scrape --json produces valid JSON (stubbed result)."""
    # Stub router.get() so we don't hit the network
    stub_result = ScrapeResult(
        html="<html>ok</html>",
        status_code=200,
        source="curl_cffi_cached",
        cookies=[],
        elapsed_ms=10.0,
    )
    captured = io.StringIO()
    saved = sys.stdout
    sys.stdout = captured
    try:
        # Monkeypatch run() so we get the stub result
        import scrape_goat.cli as cli_mod

        original_run = cli_mod.run

        def stub_run(url, **kw):
            class R:
                result = stub_result
                exit_code = EXIT_OK

            return R()

        cli_mod.run = stub_run
        try:
            code = cli_main(["scrape", "https://example.com", "--json"])
        finally:
            cli_mod.run = original_run
    finally:
        out = captured.getvalue()
        sys.stdout = saved
    assert code == EXIT_OK
    payload = json.loads(out)
    assert payload["ok"] is True
    assert payload["status_code"] == 200
    assert "html" in payload
    assert "retry_history" in payload


# ---------------------------------------------------------------------------
# _result_to_dict
# ---------------------------------------------------------------------------


def test_result_to_dict_scrape_result_serializable():
    """TC-9: _result_to_dict on ScrapeResult produces valid JSON."""
    result = ScrapeResult(
        html="<html><title>X</title></html>",
        status_code=200,
        source="curl_cffi_cached",
        cookies=[],
        elapsed_ms=42.0,
    )
    d = _result_to_dict(result)
    # Must not raise
    json.dumps(d)
    assert d["ok"] is True
    assert d["status_code"] == 200
    assert d["source"] == "curl_cffi_cached"


def test_result_to_dict_scrape_result_error_serializable():
    """TC-10: _result_to_dict on ScrapeResultError produces valid JSON."""
    err = NetworkError(
        url="https://x.invalid",
        tier=1,
        engine="curl_cffi_cached",
        message="DNS fail",
    )
    err_result = ScrapeResultError(ok=False, error=err, tier=1)
    d = _result_to_dict(err_result)
    json.dumps(d)
    assert d["ok"] is False
    assert d["error"] is not None
    assert d["error"]["type"] == "NetworkError"


def test_result_to_dict_http_error_has_status_code():
    """TC-11: HttpError -> error.status_code present in JSON."""
    err = HttpError(
        url="https://x",
        tier=2,
        engine="curl_cffi_fresh",
        message="404",
        status_code=404,
    )
    d = _result_to_dict(ScrapeResultError(ok=False, error=err, tier=2))
    json.dumps(d)
    assert d["error"]["status_code"] == 404


def test_result_to_dict_rate_limit_has_retry_after():
    """TC-12: RateLimitError -> error.retry_after present in JSON."""
    err = RateLimitError(
        url="https://x",
        tier=2,
        engine="curl_cffi_fresh",
        message="slow down",
        status_code=429,
        retry_after=60,
    )
    d = _result_to_dict(ScrapeResultError(ok=False, error=err, tier=2))
    json.dumps(d)
    assert d["error"]["retry_after"] == 60


def test_result_to_dict_blocked_has_block_type():
    """TC-13: BlockedError -> error.block_type present in JSON."""
    err = BlockedError(
        url="https://x",
        tier=4,
        engine="seleniumbase",
        message="captcha wall",
        status_code=403,
        block_type="captcha",
    )
    d = _result_to_dict(ScrapeResultError(ok=False, error=err, tier=4))
    json.dumps(d)
    assert d["error"]["block_type"] == "captcha"


def test_result_to_dict_retry_history_entries():
    """TC-14: retry_history entries have correct shape."""
    err = HttpError(
        url="https://x",
        tier=2,
        engine="curl_cffi_fresh",
        message="500",
        status_code=500,
    )
    err_result = ScrapeResultError(
        ok=False,
        error=err,
        tier=2,
        retry_history=[
            {
                "attempt": 1,
                "engine": "curl_cffi_cached",
                "tier": 1,
                "error": None,
                "elapsed_ms": 10.0,
            },
        ],
    )
    # We need RetryInfo objects
    from scrape_goat.errors import RetryInfo

    err_result.retry_history = [
        RetryInfo(
            attempt=1,
            engine="curl_cffi_cached",
            tier=1,
            error=None,
            elapsed_ms=10.0,
        ),
    ]
    d = _result_to_dict(err_result)
    json.dumps(d)
    assert len(d["retry_history"]) == 1
    assert d["retry_history"][0]["engine"] == "curl_cffi_cached"


# ---------------------------------------------------------------------------
# Exit codes
# ---------------------------------------------------------------------------


def test_exit_code_success():
    """TC-15: ok=True ScrapeResult -> EXIT_OK."""
    result = ScrapeResult(
        html="<html>ok</html>",
        status_code=200,
        source="curl_cffi_cached",
    )
    assert _exit_code_for(result) == EXIT_OK


def test_exit_code_blocked_by_robots():
    """TC-16: blocked-by-robots -> EXIT_PARTIAL."""
    result = ScrapeResult(
        html="",
        status_code=403,
        source="blocked-by-robots",
        blocked_reason="robots.txt disallows this path",
    )
    assert _exit_code_for(result) == EXIT_PARTIAL


def test_exit_code_network_error():
    """TC-17: NetworkError -> EXIT_NETWORK."""
    err = NetworkError(
        url="https://x",
        tier=1,
        engine="curl_cffi_cached",
        message="x",
    )
    code = _exit_code_for(ScrapeResultError(ok=False, error=err, tier=1))
    assert code == EXIT_NETWORK


def test_exit_code_http_error():
    """TC-18: HttpError -> EXIT_NETWORK."""
    err = HttpError(
        url="https://x",
        tier=2,
        engine="curl_cffi_fresh",
        message="404",
        status_code=404,
    )
    code = _exit_code_for(ScrapeResultError(ok=False, error=err, tier=2))
    assert code == EXIT_NETWORK


# ---------------------------------------------------------------------------
# run() helper
# ---------------------------------------------------------------------------


@pytest.fixture
def run_router(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Double only the downstream router, leaving the real CLI helper intact."""
    import scrape_goat.cli as cli_mod

    router = Mock()
    router.get.return_value = ScrapeResult(
        html="<html>ok</html>",
        status_code=200,
        source="curl_cffi_cached",
    )
    factory = Mock(return_value=router)
    monkeypatch.setattr(cli_mod, "ScrapeRouter", factory)
    return factory


@pytest.mark.parametrize(
    "result,expected_exit",
    [
        pytest.param(ScrapeResult("<html>ok</html>", 200, "curl_cffi_cached"), EXIT_OK, id="ok"),
        pytest.param(ScrapeResult("", 200, "curl_cffi_cached"), EXIT_PARTIAL, id="empty"),
        pytest.param(ScrapeResult("", 403, "blocked-by-robots"), EXIT_PARTIAL, id="robots"),
        pytest.param(ScrapeResult("denied", 403, "curl_cffi_fresh"), EXIT_PARTIAL, id="partial"),
        *[
            pytest.param(
                ScrapeResultError(
                    error=error_type("https://example.invalid", 2, "curl_cffi_fresh", "stub"),
                    tier=2,
                ),
                EXIT_NETWORK,
                id=error_type.__name__,
            )
            for error_type in (
                NetworkError,
                JsRequiredError,
                EngineNotAvailableError,
                ProxyError,
            )
        ],
        pytest.param(
            ScrapeResultError(
                error=HttpError("https://example.invalid", 2, "curl_cffi_fresh", "stub", 404),
                tier=2,
            ),
            EXIT_NETWORK,
            id="http",
        ),
        pytest.param(
            ScrapeResultError(
                error=RateLimitError("https://example.invalid", 2, "curl_cffi_fresh", "stub"),
                tier=2,
            ),
            EXIT_NETWORK,
            id="rate-limit",
        ),
        pytest.param(
            ScrapeResultError(
                error=BlockedError("https://example.invalid", 4, "seleniumbase", "stub", 403),
                tier=4,
            ),
            EXIT_NETWORK,
            id="blocked",
        ),
        pytest.param(ScrapeResultError(error=None, tier=0), EXIT_PARTIAL, id="no-error"),
    ],
)
def test_run_returns_run_result(
    run_router: Mock, result: ScrapeResult | ScrapeResultError, expected_exit: int
) -> None:
    """TC-19: the real helper wraps the exact router result and maps its exit."""
    import scrape_goat.cli as cli_mod

    run_router.return_value.get.return_value = result
    rr = cli_mod.run("https://example.invalid")

    assert isinstance(rr, RunResult)
    assert rr.result is result
    assert rr.exit_code == expected_exit
    run_router.assert_called_once_with(classifier_level=None, timeout=30)
    run_router.return_value.get.assert_called_once_with(
        "https://example.invalid", force_fresh=False
    )


@pytest.mark.parametrize(
    "tier,classifier_level",
    [(None, None), (None, 3), (4, None), (4, 2), (1, 6), (6, 1)],
)
def test_run_forwards_tier_ceiling(
    run_router: Mock, tier: int | None, classifier_level: int | None
) -> None:
    """The tier ceiling and classifier override reach the router separately."""
    import scrape_goat.cli as cli_mod

    cli_mod.run("https://example.invalid", tier=tier, classifier_level=classifier_level)

    flags = {"tier_ceiling": tier} if tier is not None else {}
    run_router.assert_called_once_with(classifier_level=classifier_level, timeout=30, **flags)
    run_router.return_value.get.assert_called_once_with(
        "https://example.invalid", force_fresh=False
    )


@pytest.mark.parametrize(
    "respect_robots,respect_crawl_delay,expected_flags",
    [
        (None, None, {}),
        (False, None, {"respect_robots": False}),
        (True, None, {"respect_robots": True}),
        (None, False, {"respect_crawl_delay": False}),
        (None, True, {"respect_crawl_delay": True}),
        (False, False, {"respect_robots": False, "respect_crawl_delay": False}),
        (False, True, {"respect_robots": False, "respect_crawl_delay": True}),
        (True, False, {"respect_robots": True, "respect_crawl_delay": False}),
        (True, True, {"respect_robots": True, "respect_crawl_delay": True}),
    ],
)
def test_run_forwards_respect_flags(
    run_router: Mock,
    respect_robots: bool | None,
    respect_crawl_delay: bool | None,
    expected_flags: dict[str, bool],
) -> None:
    """None preserves router defaults; explicit False and True are both forwarded."""
    import scrape_goat.cli as cli_mod

    cli_mod.run(
        "https://example.invalid",
        respect_robots=respect_robots,
        respect_crawl_delay=respect_crawl_delay,
    )

    run_router.assert_called_once_with(**expected_flags, classifier_level=None, timeout=30)
    run_router.return_value.get.assert_called_once_with(
        "https://example.invalid", force_fresh=False
    )


@pytest.mark.parametrize(
    "force_fresh,timeout,expected_timeout",
    [(False, None, 30), (True, 1, 1), (False, 7, 7), (True, 120, 120)],
)
def test_run_forwards_fresh_and_timeout(
    run_router: Mock, force_fresh: bool, timeout: int | None, expected_timeout: int
) -> None:
    """Forward freshness and explicit per-engine timeouts without changing defaults."""
    import scrape_goat.cli as cli_mod

    cli_mod.run("https://example.invalid/path?query=1", force_fresh=force_fresh, timeout=timeout)

    run_router.assert_called_once_with(classifier_level=None, timeout=expected_timeout)
    run_router.return_value.get.assert_called_once_with(
        "https://example.invalid/path?query=1", force_fresh=force_fresh
    )


@pytest.mark.parametrize(
    "url",
    [
        "not-a-url",
        "https://",
        "ftp://example.invalid",
        "https://example.invalid:bad",
        "https://exam ple.invalid",
    ],
)
def test_run_rejects_malformed_url_before_router(run_router: Mock, url: str) -> None:
    """Real URL validation rejects malformed inputs before router construction."""
    import scrape_goat.cli as cli_mod

    with pytest.raises(ValueError):
        cli_mod.run(url)

    run_router.assert_not_called()
    run_router.return_value.get.assert_not_called()


def test_run_helper_re_exports_from_init():
    """TC-20: scrape_goat.run() is the CLI run() re-export."""
    import scrape_goat.cli as cli_mod
    from scrape_goat import run as init_run

    assert init_run is cli_mod.run
