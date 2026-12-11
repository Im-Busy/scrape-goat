"""MCP (Model Context Protocol) server for scrape-goat.

Exposes the multi-engine web scraping orchestrator as MCP tools for AI
agent consumption via stdio transport.

Tools
-----
- ``scrape``      Fetch a URL through the 6-tier escalation chain.
- ``engines``     List all six engines with their install status.
- ``version``     Print the package version.

Usage
-----
    scrape-goat-mcp
    uvx --from scrape-goat scrape-goat-mcp

Connecting (example MCP client config):
    {
        "mcpServers": {
            "scrape-goat": {
                "command": "scrape-goat-mcp"
            }
        }
    }
"""

from __future__ import annotations

import asyncio
import os
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from scrape_goat import __version__
from scrape_goat._mcp_worker import WorkerError, run_anonymous_request
from scrape_goat.cli import run
from scrape_goat.errors import ScrapeError
from scrape_goat.profiles import SessionInteractionRequired
from scrape_goat.router import ScrapeRouter, _validate_bounded_request

# Engine tier labels in the canonical escalation order. Tupled with the
# engine-internal status dict key so the ``engines`` tool stays a single
# comprehension and the line-length budget stays well below 100 chars.
_ENGINE_TABLE: tuple[tuple[int, str], ...] = (
    (1, "curl_cffi_cached"),
    (2, "curl_cffi_fresh"),
    (3, "scrapling"),
    (4, "seleniumbase"),
    (5, "cloakbrowser"),
    (6, "byparr"),
)
_MaxTier = Annotated[int, Field(strict=True, ge=1, le=2)] | None
_RequestLimit = Annotated[int, Field(strict=True, ge=1)] | None
_NonnegativeLimit = Annotated[int, Field(strict=True, ge=0)] | None
_RequestTimeout = (
    Annotated[float, Field(strict=True, gt=0, le=300)]
    | Annotated[int, Field(strict=True, gt=0, le=300)]
    | None
)


def create_mcp_server() -> FastMCP:
    """Create and configure the FastMCP server with the three tools.

    Returns:
        A configured FastMCP instance ready to run over stdio.
    """
    mcp = FastMCP(
        "scrape-goat",
        instructions=(
            "Multi-engine web scraping orchestrator with 6-tier progressive "
            "escalation. Use `scrape` to fetch a URL — the router tries the "
            "fastest engine first (curl_cffi cached) and only escalates to "
            "browser-based Cloudflare bypass (Scrapling, SeleniumBase UC, "
            "CloakBrowser, Byparr) when needed. Use `engines` to see which "
            "engines are installed in the current environment."
        ),
    )

    @mcp.tool(
        name="scrape",
        description=(
            "Fetch a URL through the 6-tier escalation chain. Returns JSON "
            "with html, status_code, source (engine name), parsed "
            "(title/text/links/images/meta_description), retry_history, "
            "and error if any. Optional flags: tier (1-6 engine ceiling), "
            "force_fresh (skip rung cache), no_respect_robots, "
            "no_respect_crawl_delay, classifier_level (1-6 override), "
            "timeout (per-engine seconds), session (none, auto, ask, or enrolled alias), "
            "session_scope, require_auth. max_tier 1 or 2 with session='none' and an existing "
            "absolute cache_dir enables an anonymous HTTP-only request child. max_requests, "
            "max_redirects, and max_retries default to 2, 0, and 0 in this mode. request_timeout "
            "sets its whole-request deadline (default 60 seconds, maximum 300). "
            "Session selection never prompts on stdin; "
            "interaction_required asks the harness for user assistance. Cookies are redacted."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, openWorldHint=True, idempotentHint=False
        ),
    )
    async def scrape_tool(
        url: str,
        tier: int | None = None,
        force_fresh: bool = False,
        no_respect_robots: bool = False,
        no_respect_crawl_delay: bool = False,
        classifier_level: int | None = None,
        timeout: int | None = None,
        session: str = "auto",
        session_scope: str | None = None,
        require_auth: bool = False,
        max_tier: _MaxTier = None,
        cache_dir: str | None = None,
        request_timeout: _RequestTimeout = None,
        max_requests: _RequestLimit = None,
        max_redirects: _NonnegativeLimit = None,
        max_retries: _NonnegativeLimit = None,
    ) -> dict[str, Any]:
        """Scrape one URL. Returns a JSON-serializable dict."""
        if max_tier is None and any(
            value is not None
            for value in (request_timeout, max_requests, max_redirects, max_retries)
        ):
            return {
                "ok": False,
                "error": {
                    "type": "ValueError",
                    "message": "Request deadline and limits require max_tier 1 or 2",
                },
            }
        if max_tier is not None:
            try:
                cache_root = _validate_bounded_request(
                    url,
                    max_tier,
                    cache_dir,
                    session=session,
                    session_scope=session_scope,
                    require_auth=require_auth,
                    tier=tier,
                    classifier_level=classifier_level,
                )
                options: dict[str, object] = {
                    "tier": tier,
                    "force_fresh": force_fresh,
                    "respect_robots": False if no_respect_robots else None,
                    "respect_crawl_delay": False if no_respect_crawl_delay else None,
                    "classifier_level": classifier_level,
                    "timeout": timeout,
                    "max_requests": max_requests,
                    "max_redirects": max_redirects,
                    "max_retries": max_retries,
                }
                return await run_anonymous_request(
                    url,
                    max_tier=max_tier,
                    cache_dir=str(cache_root),
                    request_timeout=60 if request_timeout is None else request_timeout,
                    options=options,
                )
            except SessionInteractionRequired as exc:
                return exc.as_dict()
            except ValueError as exc:
                return {"ok": False, "error": _serialize_error(exc)}
            except WorkerError as exc:
                return {
                    "ok": False,
                    "error": {
                        "type": "WorkerCleanupError",
                        "message": str(exc),
                    },
                }

        session_options: dict[str, Any] = {}
        if session != "auto" or session_scope is not None or require_auth:
            session_options = {
                "session": session,
                "session_scope": session_scope,
                "require_auth": require_auth,
            }
        if cache_dir is not None:
            session_options["cache_dir"] = cache_dir
        try:
            # FastMCP invokes sync tools on its event-loop thread. Browser SDKs
            # need a thread without that loop (asyncio.run / sync Playwright).
            rr = await asyncio.to_thread(
                run,
                url,
                tier=tier,
                force_fresh=force_fresh,
                respect_robots=False if no_respect_robots else None,
                respect_crawl_delay=False if no_respect_crawl_delay else None,
                classifier_level=classifier_level,
                timeout=timeout,
                **session_options,
            )
        except SessionInteractionRequired as exc:
            return exc.as_dict()
        except ScrapeError as e:
            return {"ok": False, "error": _serialize_error(e)}
        except ValueError as e:
            return {"ok": False, "error": _serialize_error(e)}

        # Mirror the `scrape --json` contract (cli._result_to_dict).
        # ``run()`` never returns None — it returns either a ScrapeResult or
        # a ScrapeResultError; either way the dict shape is JSON-safe.
        return _result_to_dict(rr.result)

    @mcp.tool(
        name="engines",
        description=(
            "List the six engines with their tier number and whether the "
            "Python dependency is importable (not browser/service readiness). "
            "Returns JSON with `engines: [{tier, name, installed}, ...]`."
        ),
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, openWorldHint=False, idempotentHint=True
        ),
    )
    def engines_tool() -> dict[str, Any]:
        """Report which engines are installed."""
        # Inventory is purely offline; avoid constructing caches for a read-only report.
        status = ScrapeRouter.engine_status()
        engines = [
            {
                "tier": t,
                "name": n,
                "installed": bool(status.get(n, False)),
                "readiness": "not_checked" if status.get(n, False) else "unavailable",
            }
            for t, n in _ENGINE_TABLE
        ]
        return {"version": __version__, "engines": engines}

    @mcp.tool(
        name="version",
        description="Return the scrape-goat package version.",
        annotations=ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, openWorldHint=False, idempotentHint=True
        ),
    )
    def version_tool() -> str:
        """Return the package version string."""
        return f"scrape-goat {__version__}"

    return mcp


# Serialization helpers (mirror scrape_goat.cli._result_to_dict shape).


def _result_to_dict(result: Any) -> dict[str, Any]:
    """Serialize a ScrapeResult or ScrapeResultError to a JSON-safe dict.

    Mirrors ``scrape_goat.cli._result_to_dict`` so the MCP tool output is
    identical to ``scrape-goat scrape URL --json``.
    """
    from scrape_goat.cli import _result_to_dict as _cli_result_to_dict

    return _cli_result_to_dict(result)


def _serialize_error(err: BaseException) -> dict[str, Any]:
    """Convert a ScrapeError or bare exception into a JSON-safe dict."""
    if isinstance(err, ScrapeError):
        payload: dict[str, Any] = {
            "type": type(err).__name__,
            "url": getattr(err, "url", ""),
            "tier": getattr(err, "tier", 0),
            "engine": getattr(err, "engine", ""),
            "message": getattr(err, "message", str(err)),
        }
        # Preserve HttpError / RateLimitError / BlockedError specifics.
        status = getattr(err, "status_code", None)
        if status is not None:
            payload["status_code"] = status
        retry_after = getattr(err, "retry_after", None)
        if retry_after is not None:
            payload["retry_after"] = retry_after
        block_type = getattr(err, "block_type", None)
        if block_type is not None:
            payload["block_type"] = block_type
        return payload
    return {"type": type(err).__name__, "message": str(err)}


# Entry point.


def main() -> None:
    """stdio entry point for the scrape-goat MCP server.

    Honors the ``SCRAPE_GOAT_MCP_TRANSPORT`` environment variable for
    transport selection. stdio is the default and only option today; an
    HTTP/SSE transport is intentionally out of scope for this build.
    """
    transport = os.environ.get("SCRAPE_GOAT_MCP_TRANSPORT", "stdio").strip().lower()
    if transport != "stdio":
        raise SystemExit(
            f"unsupported SCRAPE_GOAT_MCP_TRANSPORT={transport!r}; "
            "only 'stdio' is supported in this build"
        )

    mcp = create_mcp_server()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
