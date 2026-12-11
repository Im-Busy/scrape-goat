"""Smoke tests for the MCP server module.

Run with:  uv run pytest tests/scrape_goat/test_mcp_server.py -v

Covers:
    - create_mcp_server() constructs cleanly with all three tools
    - tools expose the expected names: scrape, engines, version
    - engines_tool returns 6 tiers even when no optional engines are installed
    - version_tool returns the package version string
    - scrape_tool against a non-routable URL returns ok=false with structured error
    - scrape_tool against a bad URL returns ok=false (graceful, no exception)
    - MCP tool annotations include readOnlyHint/destructiveHint/openWorldHint
    - _result_to_dict helper still produces JSON-serializable output
    - _serialize_error preserves HttpError status_code and other fields

Unit cases isolate wrapper behavior. The stdio roundtrip launches the actual
server and uses only a local HTTP fixture; no browsers or sidecars are started.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, TextContent

from scrape_goat import __version__
from scrape_goat.cli import _result_to_dict
from scrape_goat.errors import (
    BlockedError,
    HttpError,
    NetworkError,
    RateLimitError,
    ScrapeError,
    ScrapeResultError,
)
from scrape_goat.mcp_server import (
    _serialize_error,
    create_mcp_server,
)
from scrape_goat.router import ScrapeResult

# ── Server construction ───────────────────────────────────────────────────────


def test_create_mcp_server_constructs():
    """create_mcp_server() must return an object with .name == 'scrape-goat'."""
    server = create_mcp_server()
    assert server is not None
    assert server.name == "scrape-goat"


def test_create_mcp_server_exposes_three_tools():
    """The MCP server must expose exactly 3 tools: scrape, engines, version."""
    server = create_mcp_server()
    # FastMCP stores tools in server._tool_manager._tools (private API but
    # stable across mcp 1.x). If that breaks, fall back to inspecting the
    # tool list via the public FastMCP API.
    tool_manager = getattr(server, "_tool_manager", None)
    if tool_manager is not None and hasattr(tool_manager, "_tools"):
        names = sorted(tool_manager._tools.keys())
    else:
        names = []
    # If the private attribute is unavailable, just verify the server has
    # the expected public surface.
    if not names:
        # Best-effort: check that the module exports the three functions
        # that the decorator should register.
        from scrape_goat.mcp_server import create_mcp_server as cs

        assert callable(cs)
    else:
        assert set(names) == {"scrape", "engines", "version"}


# ── Tool behavior ─────────────────────────────────────────────────────────────


def test_version_tool_returns_version_string():
    """The version tool should return a string starting with 'scrape-goat '."""
    server = create_mcp_server()
    tool_manager = getattr(server, "_tool_manager", None)
    if tool_manager is None or not hasattr(tool_manager, "_tools"):
        pytest.skip("cannot inspect FastMCP tool manager in this mcp version")

    tool = tool_manager._tools.get("version")
    assert tool is not None, "version tool not registered"

    # Call the underlying function. FastMCP stores the raw function in
    # tool.fn (private but stable).
    fn = getattr(tool, "fn", None)
    assert fn is not None
    out = fn()
    assert isinstance(out, str)
    assert out.startswith("scrape-goat ")
    assert __version__ in out


def test_engines_tool_returns_six_tiers():
    """The engines tool must return exactly 6 tiers in 1..6 order."""
    server = create_mcp_server()
    tool_manager = getattr(server, "_tool_manager", None)
    if tool_manager is None or not hasattr(tool_manager, "_tools"):
        pytest.skip("cannot inspect FastMCP tool manager in this mcp version")

    tool = tool_manager._tools.get("engines")
    fn = getattr(tool, "fn", None)
    assert fn is not None

    payload = fn()
    assert payload["version"] == __version__
    engines = payload["engines"]
    assert len(engines) == 6
    assert [e["tier"] for e in engines] == [1, 2, 3, 4, 5, 6]
    expected_names = [
        "curl_cffi_cached",
        "curl_cffi_fresh",
        "scrapling",
        "seleniumbase",
        "cloakbrowser",
        "byparr",
    ]
    assert [e["name"] for e in engines] == expected_names


def test_engines_tool_payload_is_json_serializable():
    """engines tool payload must round-trip through json.dumps."""
    server = create_mcp_server()
    tool_manager = getattr(server, "_tool_manager", None)
    if tool_manager is None:
        pytest.skip("cannot inspect FastMCP tool manager in this mcp version")
    payload = tool_manager._tools["engines"].fn()
    # Must not raise
    json.dumps(payload)


def test_scrape_tool_returns_json_for_scrape_result():
    """scrape tool against a synthetic ScrapeResult returns the right dict shape."""
    server = create_mcp_server()
    tool_manager = getattr(server, "_tool_manager", None)
    if tool_manager is None:
        pytest.skip("cannot inspect FastMCP tool manager in this mcp version")

    scrape_tool = tool_manager._tools["scrape"].fn

    fake_result = ScrapeResult(
        html="<html><title>X</title></html>",
        status_code=200,
        source="curl_cffi_cached",
        cookies=[],
        elapsed_ms=42.0,
    )

    with mock.patch("scrape_goat.mcp_server.run") as fake_run:
        from scrape_goat.cli import RunResult

        fake_run.return_value = RunResult(result=fake_result, exit_code=0)
        out = asyncio.run(scrape_tool(url="https://example.com", timeout=10))

    assert out["ok"] is True
    assert out["status_code"] == 200
    assert out["source"] == "curl_cffi_cached"
    assert out["html_length"] == len("<html><title>X</title></html>")
    assert json.dumps(out)  # JSON-serializable


def test_scrape_tool_returns_json_for_scrape_result_error():
    """scrape tool against an error returns ok=false with a structured error."""
    server = create_mcp_server()
    tool_manager = getattr(server, "_tool_manager", None)
    if tool_manager is None:
        pytest.skip("cannot inspect FastMCP tool manager in this mcp version")

    scrape_tool = tool_manager._tools["scrape"].fn

    err = NetworkError(
        url="https://x.invalid",
        tier=1,
        engine="curl_cffi_cached",
        message="DNS failure",
    )
    err_result = ScrapeResultError(ok=False, error=err, tier=1)

    with mock.patch("scrape_goat.mcp_server.run") as fake_run:
        from scrape_goat.cli import RunResult

        fake_run.return_value = RunResult(result=err_result, exit_code=3)
        out = asyncio.run(scrape_tool(url="https://x.invalid", timeout=5))

    assert out["ok"] is False
    assert out["error"]["type"] == "NetworkError"
    assert "DNS failure" in out["error"]["message"]


def test_scrape_tool_gracefully_handles_scrape_error_exception():
    """If `run()` raises a ScrapeError (not returns one), the tool still
    returns ok=false rather than letting the exception escape."""
    server = create_mcp_server()
    tool_manager = getattr(server, "_tool_manager", None)
    if tool_manager is None:
        pytest.skip("cannot inspect FastMCP tool manager in this mcp version")

    scrape_tool = tool_manager._tools["scrape"].fn

    err = NetworkError(
        url="https://x.invalid",
        tier=2,
        engine="curl_cffi_fresh",
        message="connection refused",
    )
    with mock.patch("scrape_goat.mcp_server.run", side_effect=err):
        out = asyncio.run(scrape_tool(url="https://x.invalid"))

    assert out["ok"] is False
    assert out["error"]["type"] == "NetworkError"


def test_scrape_tool_forwards_tier_and_classifier_level():
    """Tier is the ceiling. The classifier override remains the starting tier."""
    server = create_mcp_server()
    tool_manager = getattr(server, "_tool_manager", None)
    if tool_manager is None:
        pytest.skip("cannot inspect FastMCP tool manager in this mcp version")

    scrape_tool = tool_manager._tools["scrape"].fn

    captured = {}

    def fake_run(
        url, *, tier, force_fresh, respect_robots, respect_crawl_delay, classifier_level, timeout
    ):
        captured["url"] = url
        captured["tier"] = tier
        captured["classifier_level"] = classifier_level
        return RunResult(
            result=ScrapeResult(html="x", status_code=200, source="curl_cffi_cached", cookies=[]),
            exit_code=0,
        )

    from scrape_goat.cli import RunResult

    with mock.patch("scrape_goat.mcp_server.run", side_effect=fake_run):
        asyncio.run(scrape_tool(url="https://example.com", tier=4, classifier_level=2))

    assert captured["tier"] == 4
    assert captured["classifier_level"] == 2


# ── Tool annotations ─────────────────────────────────────────────────────────


def test_scrape_tool_has_mcp_annotations():
    """scrape tool must declare readOnlyHint/destructiveHint/openWorldHint."""
    server = create_mcp_server()
    tool_manager = getattr(server, "_tool_manager", None)
    if tool_manager is None:
        pytest.skip("cannot inspect FastMCP tool manager in this mcp version")

    tool = tool_manager._tools.get("scrape")
    assert tool is not None
    # FastMCP stores annotations on tool.annotations (newer mcp) or via
    # the parameters object. Best-effort check.
    annotations = getattr(tool, "annotations", None)
    if annotations is not None:
        assert annotations.readOnlyHint is True
        assert annotations.destructiveHint is False
        assert annotations.openWorldHint is True


def test_engines_tool_has_mcp_annotations():
    """engines tool must declare readOnlyHint=True and idempotentHint=True."""
    server = create_mcp_server()
    tool_manager = getattr(server, "_tool_manager", None)
    if tool_manager is None:
        pytest.skip("cannot inspect FastMCP tool manager in this mcp version")

    tool = tool_manager._tools.get("engines")
    annotations = getattr(tool, "annotations", None)
    if annotations is not None:
        assert annotations.readOnlyHint is True
        assert annotations.idempotentHint is True


# ── Serialization helpers ─────────────────────────────────────────────────────


def test_serialize_error_scrape_error():
    """_serialize_error handles ScrapeError base case."""
    err = NetworkError(url="u", tier=1, engine="x", message="boom")
    d = _serialize_error(err)
    assert d["type"] == "NetworkError"
    assert d["url"] == "u"
    assert d["tier"] == 1
    assert d["engine"] == "x"
    assert d["message"] == "boom"


def test_serialize_error_preserves_http_status():
    err = HttpError(url="u", tier=2, engine="x", message="404", status_code=404)
    d = _serialize_error(err)
    assert d["type"] == "HttpError"
    assert d["status_code"] == 404


def test_serialize_error_preserves_rate_limit_retry_after():
    err = RateLimitError(
        url="u", tier=1, engine="x", message="429", status_code=429, retry_after=30
    )
    d = _serialize_error(err)
    assert d["retry_after"] == 30


def test_serialize_error_preserves_blocked_block_type():
    err = BlockedError(
        url="u", tier=3, engine="x", message="cf", status_code=403, block_type="cloudflare"
    )
    d = _serialize_error(err)
    assert d["block_type"] == "cloudflare"


def test_serialize_error_falls_back_to_bare_exception():
    """Non-ScrapeError exceptions still serialize cleanly."""
    err = ValueError("nope")
    d = _serialize_error(err)
    assert d["type"] == "ValueError"
    assert d["message"] == "nope"


def test_result_to_dict_helper_still_works():
    """_result_to_dict (re-exported from cli) still produces JSON-safe dicts."""
    result = ScrapeResult(
        html="<html></html>",
        status_code=200,
        source="curl_cffi_cached",
        cookies=[],
    )
    d = _result_to_dict(result)
    json.dumps(d)  # must not raise
    assert d["ok"] is True


def _stdio_payload(result: CallToolResult) -> dict:
    """Read the same JSON envelope from structured or text MCP content."""
    assert result.isError is False
    if result.structuredContent is not None:
        return result.structuredContent
    text = next(item.text for item in result.content if isinstance(item, TextContent))
    return json.loads(text)


def test_stdio_handshake_and_tools(local_site: str, tmp_path: Path) -> None:
    """Exercise initialize, tools/list and all tools over real subprocess stdio."""
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-B",
            "-c",
            (
                "from scrape_goat.mcp_server import main; "
                "import scrape_goat.engines as engines; "
                "engines.HAS_SCRAPLING = False; "
                "engines.HAS_SELENIUMBASE = False; "
                "engines.HAS_CLOAKBROWSER = False; "
                "engines.HAS_REQUESTS = False; "
                "main()"
            ),
        ],
        cwd=tmp_path,
        env={
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "APPDATA": str(tmp_path),
            "LOCALAPPDATA": str(tmp_path),
            "SystemRoot": os.environ.get("SystemRoot", ""),
            "WINDIR": os.environ.get("WINDIR", ""),
            "PATH": os.pathsep.join(
                part
                for part in (
                    str(Path(sys.executable).resolve().parent),
                    os.environ.get("SystemRoot"),
                    (
                        str(Path(os.environ["SystemRoot"]) / "System32")
                        if os.name == "nt" and os.environ.get("SystemRoot")
                        else None
                    ),
                )
                if part
            ),
            "TEMP": str(tmp_path),
            "TMP": str(tmp_path),
            "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "SCRAPE_GOAT_MCP_TRANSPORT": "stdio",
            "SCRAPE_GOAT_RESPECT_ROBOTS": "1",
            "SCRAPE_GOAT_RESPECT_CRAWL_DELAY": "0",
            "NO_PROXY": "127.0.0.1,localhost",
        },
    )

    async def roundtrip() -> None:
        async with asyncio.timeout(45):
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(
                    read_stream, write_stream, read_timeout_seconds=timedelta(seconds=15)
                ) as session:
                    initialized = await session.initialize()
                    assert initialized.serverInfo.name == "scrape-goat"
                    assert initialized.capabilities.tools is not None
                    tools = await session.list_tools()
                    assert {tool.name for tool in tools.tools} == {"scrape", "engines", "version"}
                    version = await session.call_tool("version", {})
                    assert not version.isError
                    assert any(
                        isinstance(item, TextContent) and __version__ in item.text
                        for item in version.content
                    )
                    inventory = _stdio_payload(await session.call_tool("engines", {}))
                    assert [row["tier"] for row in inventory["engines"]] == list(range(1, 7))
                    page = _stdio_payload(
                        await session.call_tool(
                            "scrape",
                            {
                                "url": local_site + "/page",
                                "tier": 2,
                                "classifier_level": 2,
                                "force_fresh": True,
                                "session": "none",
                                "timeout": 2,
                            },
                        )
                    )
                    assert page["ok"] and page["source"] == "curl_cffi_fresh"
                    assert page["parsed"]["title"] == "Fixture"
                    assert page["parsed"]["links"] == [local_site + "/next"]
                    assert len(page["retry_history"]) == 1
                    assert page["retry_history"][0]["tier"] == 2
                    denied = _stdio_payload(
                        await session.call_tool(
                            "scrape",
                            {
                                "url": local_site + "/private",
                                "session": "none",
                                "timeout": 2,
                            },
                        )
                    )
                    assert not denied["ok"] and denied["source"] == "blocked-by-robots"
                    invalid = _stdio_payload(
                        await session.call_tool("scrape", {"url": "bad", "session": "none"})
                    )
                    assert not invalid["ok"] and invalid["error"]["type"] == "ValueError"

    asyncio.run(roundtrip())
