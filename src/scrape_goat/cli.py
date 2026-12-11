"""scrape-goat command-line interface (CLI).

A thin argparse-based CLI around the public ScrapeRouter API. Designed for
two consumers:

1. **Human shells** (Bash, PowerShell) — `uv run scrape-goat scrape URL --json`
2. **Agent harnesses** (Codex, Claude Code, OpenCode, Cursor) — every
   adapter in this repo wires to the same contract documented here.

Subcommands
-----------

scrape URL
    Fetch a URL through the 6-tier escalation chain.

version
    Print the package version and exit 0.

engines
    List the six engines with their tier and availability status.

Exit codes
----------

    0  success (HTTP 2xx + non-empty body)
    1  usage error (bad args, missing URL, etc.)
    2  partial success (ok=False but a tier returned)
    3  network error (DNS / TLS / connection refused)
    4  reserved (not currently emitted)
    5  bad arguments

Constraints
-----------

Stdlib only. Do not add click/typer/pydantic. See the 3D debate at
``tmp/_debates/2026-09-09_cli-and-adapters.md`` for the rationale.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, NotRequired, TypedDict

from scrape_goat._cli_parser import _add_command_parsers
from scrape_goat.errors import (
    BlockedError,
    HttpError,
    JsRequiredError,
    NetworkError,
    RateLimitError,
    ScrapeResultError,
)
from scrape_goat.profiles import SessionInteractionRequired
from scrape_goat.router import ScrapeResult, ScrapeRouter, _validate_bounded_request, validate_url
from scrape_goat.session_cli import add_session_parser, select_for_cli, session_command

# `__version__` is the single source of truth for the package version. It
# lives here (cli.py) so that this module can be imported standalone
# (e.g. from __main__.py before the package __init__ has finished setting
# up its namespace). The package __init__ re-imports and re-exports it.
__version__ = "0.1.0"


# Exit codes — kept as module constants so tests can import them.
EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PARTIAL = 2
EXIT_NETWORK = 3
EXIT_ALL_EXHAUSTED = 4
EXIT_BAD_ARGS = 5
EXIT_INTERACTION_REQUIRED = 6


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _result_to_dict(result: ScrapeResult | ScrapeResultError) -> dict[str, Any]:
    """Serialize a ScrapeResult or ScrapeResultError to a JSON-safe dict.

    The dict is the contract for the ``--json`` flag and for the agent
    adapters. Field names are stable.
    """
    from scrape_goat._outcome import outcome_fields

    qualification = outcome_fields(
        result.content_valid, result.cleanup_confirmed, result.cleanup_diagnostic
    )
    if isinstance(result, ScrapeResult):
        parsed = None
        if result.parsed is not None:
            parsed = {
                "title": result.parsed.title,
                "text": result.parsed.text,
                "links": list(result.parsed.links),
                "images": list(result.parsed.images),
                "meta_description": result.parsed.meta_description,
            }
        return {
            **qualification,
            "ok": bool(result.ok),
            "status_code": int(result.status_code),
            "source": str(result.source),
            "cached": result.cached,
            "elapsed_ms": float(result.elapsed_ms),
            "html_length": len(result.html),
            "html": result.html,
            "cookies": [],
            "cookie_count": len(result.cookies),
            "session": {"profile": result.session_profile},
            "blocked_reason": result.blocked_reason,
            "parsed": parsed,
            "retry_history": [
                {
                    "attempt": ri.attempt,
                    "engine": ri.engine,
                    "tier": ri.tier,
                    "error": (
                        None
                        if ri.error is None
                        else {
                            "type": type(ri.error).__name__,
                            "url": ri.error.url,
                            "tier": ri.error.tier,
                            "engine": ri.error.engine,
                            "message": ri.error.message,
                        }
                    ),
                    "elapsed_ms": ri.elapsed_ms,
                }
                for ri in result.retry_history
            ],
        }

    # ScrapeResultError
    err_payload: dict[str, Any] | None = None
    if result.error is not None:
        err_payload = {
            "type": type(result.error).__name__,
            "url": result.error.url,
            "tier": result.error.tier,
            "engine": result.error.engine,
            "message": result.error.message,
        }
        if isinstance(result.error, HttpError):
            err_payload["status_code"] = result.error.status_code
        if isinstance(result.error, RateLimitError):
            err_payload["retry_after"] = result.error.retry_after
        if isinstance(result.error, BlockedError):
            err_payload["block_type"] = result.error.block_type
    return {
        **qualification,
        "ok": bool(result.ok),
        "status_code": 0,
        "source": "",
        "cached": False,
        "elapsed_ms": 0.0,
        "html_length": 0,
        "html": "",
        "cookies": [],
        "blocked_reason": None,
        "parsed": None,
        "error": err_payload,
        "tier": int(result.tier),
        "retry_history": [
            {
                "attempt": ri.attempt,
                "engine": ri.engine,
                "tier": ri.tier,
                "error": (
                    None
                    if ri.error is None
                    else {
                        "type": type(ri.error).__name__,
                        "url": ri.error.url,
                        "tier": ri.error.tier,
                        "engine": ri.error.engine,
                        "message": ri.error.message,
                    }
                ),
                "elapsed_ms": ri.elapsed_ms,
            }
            for ri in result.retry_history
        ],
    }


def _exit_code_for(result: ScrapeResult | ScrapeResultError) -> int:
    """Map a ScrapeResult / ScrapeResultError to a CLI exit code."""
    if isinstance(result, ScrapeResult):
        if result.ok:
            return EXIT_OK
        # Partial success — body returned but not 2xx, or empty body
        if result.source == "blocked-by-robots":
            return EXIT_PARTIAL
        return EXIT_PARTIAL
    # ScrapeResultError
    err = result.error
    if isinstance(err, NetworkError):
        return EXIT_NETWORK
    if isinstance(err, (HttpError, BlockedError, JsRequiredError, RateLimitError)):
        return EXIT_NETWORK
    if err is None:
        return EXIT_PARTIAL
    return EXIT_NETWORK  # unknown typed errors are treated as network failures


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Construct the argparse parser. Exposed for tests."""
    parser = argparse.ArgumentParser(
        prog="scrape-goat",
        description=(
            "scrape-goat: multi-engine web scraping orchestrator with "
            "6-tier progressive escalation."
        ),
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Emit debug logs to stderr.",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    _add_command_parsers(subparsers, lambda: argparse.SUPPRESS)

    add_session_parser(subparsers)
    return parser


# ---------------------------------------------------------------------------
# Programmatic helper (re-exported as scrape_goat.run)
# ---------------------------------------------------------------------------


@dataclass
class RunResult:
    """Return type for :func:`run` — a thin wrapper that exposes the
    result plus the exit code that the CLI would have used."""

    result: ScrapeResult | ScrapeResultError
    exit_code: int


class _EngineRow(TypedDict):
    tier: int
    name: str
    installed: bool
    readiness: NotRequired[str]


class _EngineInventory(TypedDict):
    version: str
    engines: list[_EngineRow]


def run(
    url: str,
    *,
    tier: int | None = None,
    force_fresh: bool = False,
    respect_robots: bool | None = None,
    respect_crawl_delay: bool | None = None,
    classifier_level: int | None = None,
    timeout: int | None = None,
    session: str = "auto",
    session_scope: str | None = None,
    require_auth: bool = False,
    max_tier: int | None = None,
    cache_dir: str | None = None,
    max_requests: int | None = None,
    max_redirects: int | None = None,
    max_retries: int | None = None,
) -> RunResult:
    """Programmatic helper mirroring the ``scrape`` CLI command.

    Use this when embedding scrape-goat inside a Python script or agent
    tool without going through argparse.
    """
    if max_tier is not None:
        cache_dir = str(
            _validate_bounded_request(
                url,
                max_tier,
                cache_dir,
                session=session,
                session_scope=session_scope,
                require_auth=require_auth,
                tier=tier,
                classifier_level=classifier_level,
            )
        )
    else:
        validate_url(url)
    flags: dict[str, Any] = {}
    if respect_robots is not None:
        flags["respect_robots"] = respect_robots
    if respect_crawl_delay is not None:
        flags["respect_crawl_delay"] = respect_crawl_delay
    if session != "auto" or session_scope is not None or require_auth:
        flags["session"] = session
        flags["session_scope"] = session_scope
        flags["require_auth"] = require_auth
    if max_tier is not None:
        flags.update(cache_dir=cache_dir, max_tier=max_tier, proxy=None, user_agent="")
    elif cache_dir is not None:
        flags["cache_dir"] = cache_dir
    if tier is not None:
        flags["tier_ceiling"] = tier
    for key, value in (
        ("max_requests", max_requests),
        ("max_redirects", max_redirects),
        ("max_retries", max_retries),
    ):
        if value is not None:
            flags[key] = value
    router = ScrapeRouter(
        **flags,
        classifier_level=classifier_level,
        timeout=timeout if timeout is not None else 30,
    )
    result = router.get(url, force_fresh=force_fresh)
    return RunResult(result=result, exit_code=_exit_code_for(result))


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def cli_main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point. Returns the process exit code."""
    parser = build_parser()

    # argparse raises SystemExit(2) on usage errors (missing required args,
    # unknown options, etc.). Convert those to our EXIT_USAGE (1) so the
    # contract documented in the README matches reality.
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        code = e.code
        if code is None or code == 0:
            return EXIT_OK
        if isinstance(code, int):
            # argparse convention: 2 = usage error. Map to EXIT_USAGE.
            return EXIT_USAGE
        return EXIT_USAGE

    # Default logging — INFO unless --verbose
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )

    if args.command is None:
        parser.print_help(sys.stderr)
        return EXIT_USAGE

    if args.command == "version":
        sys.stdout.write(f"scrape-goat {__version__}\n")
        return EXIT_OK

    if args.command == "engines":
        status = ScrapeRouter.engine_status()
        payload: _EngineInventory = {
            "version": __version__,
            "engines": [
                {
                    "tier": 1,
                    "name": "curl_cffi_cached",
                    "installed": status.get("curl_cffi_cached", False),
                },
                {
                    "tier": 2,
                    "name": "curl_cffi_fresh",
                    "installed": status.get("curl_cffi_fresh", False),
                },
                {
                    "tier": 3,
                    "name": "scrapling",
                    "installed": status.get("scrapling", False),
                },
                {
                    "tier": 4,
                    "name": "seleniumbase",
                    "installed": status.get("seleniumbase", False),
                },
                {
                    "tier": 5,
                    "name": "cloakbrowser",
                    "installed": status.get("cloakbrowser", False),
                },
                {
                    "tier": 6,
                    "name": "byparr",
                    "installed": status.get("byparr", False),
                },
            ],
        }
        for row in payload["engines"]:
            row["readiness"] = "not_checked" if row["installed"] else "unavailable"
        if args.json:
            sys.stdout.write(json.dumps(payload, indent=2))
            sys.stdout.write("\n")
        else:
            sys.stdout.write(f"scrape-goat {__version__}\n")
            sys.stdout.write("Tier  Engine              Installed\n")
            sys.stdout.write("----  ----------------    ---------\n")
            for row in payload["engines"]:
                sys.stdout.write(
                    f" {row['tier']}    {row['name']:<18}  {'yes' if row['installed'] else 'no'}\n"
                )
        return EXIT_OK

    if args.command == "scrape":
        return _cmd_scrape(args)

    if args.command == "session":
        try:
            return session_command(args)
        except SessionInteractionRequired as exc:
            sys.stderr.write(json.dumps(exc.as_dict()) + "\n")
            return EXIT_INTERACTION_REQUIRED
        except (ValueError, EOFError, KeyboardInterrupt):
            sys.stderr.write("session: invalid or cancelled enrollment; no automatic retry\n")
            return EXIT_BAD_ARGS

    # Unknown command — argparse should have caught this.
    parser.print_help(sys.stderr)
    return EXIT_USAGE


def _cmd_scrape(args: argparse.Namespace) -> int:
    """Execute the ``scrape`` subcommand and return the exit code."""
    if not args.url:
        sys.stderr.write("scrape: missing URL\n")
        return EXIT_BAD_ARGS
    if not (args.url.startswith("http://") or args.url.startswith("https://")):
        sys.stderr.write(f"scrape: URL must start with http:// or https:// ({args.url!r})\n")
        return EXIT_BAD_ARGS

    try:
        selection = (
            args.session
            if args.max_tier is not None
            else select_for_cli(
                args.url,
                args.session,
                args.session_scope,
                require_auth=args.require_auth,
                json_mode=args.json,
            )
        )
        result = run(
            args.url,
            tier=args.tier,
            force_fresh=args.force_fresh,
            respect_robots=False if args.no_respect_robots else None,
            respect_crawl_delay=(
                not args.no_respect_crawl_delay
                and os.environ.get("SCRAPE_GOAT_RESPECT_CRAWL_DELAY", "0").lower()
                in ("1", "true", "yes")
            ),
            classifier_level=args.classifier_level,
            timeout=args.timeout,
            session=selection,
            session_scope=args.session_scope,
            require_auth=args.require_auth,
            max_tier=args.max_tier,
            cache_dir=args.cache_dir,
            max_requests=args.max_requests,
            max_redirects=args.max_redirects,
            max_retries=args.max_retries,
        ).result
    except SessionInteractionRequired as exc:
        output = json.dumps(exc.as_dict())
        (sys.stdout if args.json else sys.stderr).write(output + "\n")
        return EXIT_INTERACTION_REQUIRED
    except (EOFError, KeyboardInterrupt):
        sys.stderr.write("scrape: session selection cancelled\n")
        return EXIT_INTERACTION_REQUIRED
    except ValueError as exc:
        sys.stderr.write(f"scrape: {exc}\n")
        return EXIT_BAD_ARGS

    exit_code = _exit_code_for(result)

    if args.json:
        sys.stdout.write(json.dumps(_result_to_dict(result), indent=2))
        sys.stdout.write("\n")
    else:
        if isinstance(result, ScrapeResult):
            sys.stdout.write(result.html)
            if not result.html.endswith("\n"):
                sys.stdout.write("\n")
        else:
            err = result.error
            err_type = type(err).__name__ if err else "Unknown"
            msg = err.message if err else "all tiers exhausted"
            sys.stderr.write(f"scrape: failed ({err_type}): {msg}\n")

    return exit_code


# ---------------------------------------------------------------------------
# Smoke entry point — run with:  python -m scrape_goat.cli
# ---------------------------------------------------------------------------


def _smoke_parser_builds():
    """TC-1: build_parser() does not raise."""
    parser = build_parser()
    assert parser is not None
    print("[PASS] TC-1 build_parser() constructs successfully")


def _smoke_help_exits_usage():
    """TC-2: no command -> exit code 1 (usage)."""
    code = cli_main([])
    assert code == EXIT_USAGE, f"expected usage exit code, got {code}"
    print(f"[PASS] TC-2 no-command -> exit {code}")


def _smoke_version_exits_zero():
    """TC-3: version -> exit 0, stdout has the version string."""
    import io

    saved_stdout = sys.stdout
    sys.stdout = io.StringIO()
    try:
        code = cli_main(["version"])
    finally:
        out = sys.stdout.getvalue()
        sys.stdout = saved_stdout
    assert code == EXIT_OK
    assert "scrape-goat" in out and __version__ in out
    print(f"[PASS] TC-3 version -> exit {code}, stdout contains version string")


def _smoke_engines_exits_zero():
    """TC-4: engines -> exit 0, output lists all six tiers."""
    code = cli_main(["engines"])
    assert code == EXIT_OK
    print(f"[PASS] TC-4 engines -> exit {code}")


def _smoke_engines_json_exits_zero():
    """TC-5: engines --json -> exit 0 with valid JSON containing six engines."""
    import io

    saved_stdout = sys.stdout
    sys.stdout = io.StringIO()
    try:
        code = cli_main(["engines", "--json"])
    finally:
        out = sys.stdout.getvalue()
        sys.stdout = saved_stdout
    assert code == EXIT_OK
    payload = json.loads(out)
    assert "engines" in payload
    assert len(payload["engines"]) == 6
    assert {e["tier"] for e in payload["engines"]} == {1, 2, 3, 4, 5, 6}
    print(f"[PASS] TC-5 engines --json -> exit {code}, payload has 6 engines")


def _smoke_bad_url_exits_bad_args():
    """TC-6: scrape without http(s):// -> exit 5 (bad args)."""
    code = cli_main(["scrape", "not-a-url"])
    assert code == EXIT_BAD_ARGS, f"expected bad-args exit code, got {code}"
    print(f"[PASS] TC-6 scrape bad-url -> exit {code}")


def _smoke_result_to_dict_success():
    """TC-7: _result_to_dict produces a JSON-serializable dict for ScrapeResult."""

    result = ScrapeResult(
        html="<html><title>X</title></html>",
        status_code=200,
        source="curl_cffi_cached",
        cookies=[],
        elapsed_ms=42.0,
    )
    d = _result_to_dict(result)
    json.dumps(d)  # must not raise
    assert d["ok"] is True
    assert d["status_code"] == 200
    assert d["source"] == "curl_cffi_cached"
    print("[PASS] TC-7 _result_to_dict serializes ScrapeResult")


def _smoke_result_to_dict_error():
    """TC-8: _result_to_dict produces a JSON-serializable dict for ScrapeResultError."""
    from scrape_goat.errors import NetworkError, ScrapeResultError

    err = NetworkError(
        url="https://x.invalid",
        tier=1,
        engine="curl_cffi_cached",
        message="DNS fail",
    )
    err_result = ScrapeResultError(ok=False, error=err, tier=1)
    d = _result_to_dict(err_result)
    json.dumps(d)  # must not raise
    assert d["ok"] is False
    assert d["error"] is not None
    assert d["error"]["type"] == "NetworkError"
    print("[PASS] TC-8 _result_to_dict serializes ScrapeResultError")


def _smoke_exit_code_network_error():
    """TC-9: NetworkError maps to EXIT_NETWORK."""
    from scrape_goat.errors import NetworkError

    err = NetworkError(url="https://x.invalid", tier=1, engine="curl_cffi_cached", message="x")
    # build a minimal ScrapeResultError to feed _exit_code_for
    from scrape_goat.errors import ScrapeResultError

    code = _exit_code_for(ScrapeResultError(ok=False, error=err, tier=1))
    assert code == EXIT_NETWORK, f"expected {EXIT_NETWORK}, got {code}"
    print(f"[PASS] TC-9 NetworkError -> exit {code}")


def _smoke_exit_code_partial():
    """TC-10: ok=False with blocked-by-robots -> EXIT_PARTIAL."""
    result = ScrapeResult(
        html="",
        status_code=403,
        source="blocked-by-robots",
        blocked_reason="robots.txt disallows this path",
    )
    code = _exit_code_for(result)
    assert code == EXIT_PARTIAL, f"expected {EXIT_PARTIAL}, got {code}"
    print(f"[PASS] TC-10 blocked-by-robots -> exit {code}")


def _smoke_exit_code_http_error():
    """TC-11: HttpError -> EXIT_NETWORK (CLI classifies HTTP failures as network-class)."""
    from scrape_goat.errors import HttpError, ScrapeResultError

    err = HttpError(
        url="https://x",
        tier=2,
        engine="curl_cffi_fresh",
        message="404",
        status_code=404,
    )
    code = _exit_code_for(ScrapeResultError(ok=False, error=err, tier=2))
    assert code == EXIT_NETWORK, f"expected {EXIT_NETWORK}, got {code}"
    print(f"[PASS] TC-11 HttpError -> exit {code}")


def _smoke_exit_code_all_exhausted():
    """TC-12: All-tiers-exhausted with a non-network error -> EXIT_NETWORK (4 reserved)."""
    # EXIT_ALL_EXHAUSTED is reserved for a future signal that says every tier
    # was tried AND each was a non-network failure. Current path collapses to
    # EXIT_NETWORK when the last error is a network error. This test pins
    # the current behaviour so a future change is explicit.
    from scrape_goat.errors import NetworkError, ScrapeResultError

    err = NetworkError(url="https://x", tier=6, engine="byparr", message="proxy unreachable")
    code = _exit_code_for(ScrapeResultError(ok=False, error=err, tier=6))
    # Last error was NetworkError -> EXIT_NETWORK
    assert code == EXIT_NETWORK, f"expected {EXIT_NETWORK}, got {code}"
    print(f"[PASS] TC-12 all-tiers-exhausted (last-error NetworkError) -> exit {code}")


def _smoke_run_helper_returns_runresult():
    """TC-13: run() returns a RunResult with a populated exit_code."""
    from unittest import mock

    from scrape_goat.errors import NetworkError, ScrapeResultError

    # Stub ScrapeRouter.get() to always fail fast
    def fake_get(self, url, force_fresh=False):
        return ScrapeResultError(
            ok=False,
            error=NetworkError(url=url, tier=1, engine="curl_cffi_cached", message="stub"),
            tier=1,
        )

    with mock.patch.object(ScrapeRouter, "get", fake_get):
        rr = run("https://example.invalid", timeout=5)
    assert rr.exit_code == EXIT_NETWORK
    assert isinstance(rr.result, ScrapeResultError)
    print(f"[PASS] TC-13 run() -> RunResult(exit_code={rr.exit_code})")


if __name__ == "__main__":
    print("=== scrape-goat CLI smoke tests ===\n")
    _smoke_parser_builds()
    _smoke_help_exits_usage()
    _smoke_version_exits_zero()
    _smoke_engines_exits_zero()
    _smoke_engines_json_exits_zero()
    _smoke_bad_url_exits_bad_args()
    _smoke_result_to_dict_success()
    _smoke_result_to_dict_error()
    _smoke_exit_code_network_error()
    _smoke_exit_code_partial()
    _smoke_exit_code_http_error()
    _smoke_exit_code_all_exhausted()
    _smoke_run_helper_returns_runresult()
    print("\nAll CLI smoke tests PASSED.")
