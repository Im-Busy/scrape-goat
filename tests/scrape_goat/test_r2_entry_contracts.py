"""Cache-free inventory and the original curl_cffi engine on a local fixture."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

import scrape_goat._mcp_worker as worker
import scrape_goat.engines as engines
import scrape_goat.router as router_module
import scrape_goat.session as session
from scrape_goat.cli import cli_main, run
from scrape_goat.mcp_server import create_mcp_server
from scrape_goat.profiles import ProfileStore, SessionInteractionRequired
from scrape_goat.router import ScrapeResult, ScrapeRouter, _validate_bounded_request

ROOT = Path(__file__).resolve().parents[2]
NAMES = (
    "curl_cffi_cached",
    "curl_cffi_fresh",
    "scrapling",
    "seleniumbase",
    "cloakbrowser",
    "byparr",
)
FORWARDED_ENV = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS",
)


def expected_status() -> dict[str, bool]:
    """Retain the six original import flags, not runtime readiness."""
    return {
        "curl_cffi_cached": engines.HAS_CURL_CFFI,
        "curl_cffi_fresh": engines.HAS_CURL_CFFI,
        "scrapling": engines.HAS_SCRAPLING,
        "seleniumbase": engines.HAS_SELENIUMBASE,
        "cloakbrowser": engines.HAS_CLOAKBROWSER,
        "byparr": engines.HAS_REQUESTS,
    }


def test_engine_status_supports_class_and_existing_instance_callers() -> None:
    assert ScrapeRouter.engine_status() == expected_status()
    uninitialized = object.__new__(ScrapeRouter)
    assert uninitialized.engine_status() == expected_status()


def test_max_tier_preserves_existing_router_positional_arguments(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    router = ScrapeRouter(
        None,
        "http://localhost:8191/v1",
        123,
        cache,
        False,
        7,
        False,
        True,
        3,
        "fixture-agent",
        {},
        "none",
        None,
        False,
        None,
    )

    assert router.byparr_url == "http://localhost:8191/v1"
    assert router.session_max_age == 123
    assert router.cache_dir == cache
    assert router.headless is False
    assert router.timeout == 7
    assert router.respect_robots is False
    assert router.respect_crawl_delay is True
    assert router.classifier_level == 3
    assert router.user_agent == "fixture-agent"
    assert router.session == "none"
    assert router.max_tier is None


@pytest.mark.parametrize("json_output", [False, True])
def test_inventory_never_constructs_router_or_caches(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    json_output: bool,
) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Inventory must not construct a router or a cache")

    monkeypatch.setattr(ScrapeRouter, "__post_init__", forbidden)
    for cache_type in (session.SessionCache, session.RungCache, session.RobotsCache):
        monkeypatch.setattr(cache_type, "__init__", forbidden)
    home = tmp_path / "unused-home"
    monkeypatch.setattr(Path, "home", lambda: home)

    assert cli_main(["engines", *(["--json"] if json_output else [])]) == 0

    captured = capsys.readouterr()
    if json_output:
        payload = json.loads(captured.out)
        assert payload["version"] == "0.1.0"
        assert [row["name"] for row in payload["engines"]] == list(NAMES)
        for tier, row in enumerate(payload["engines"], 1):
            assert row == {
                "tier": tier,
                "name": NAMES[tier - 1],
                "installed": expected_status()[row["name"]],
                "readiness": "not_checked" if row["installed"] else "unavailable",
            }
    else:
        assert "Tier  Engine" in captured.out
        assert all(name in captured.out for name in NAMES)
    assert not home.exists()


def test_module_inventory_entry_does_not_create_home_caches(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    environment = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHON_DOTENV_DISABLED": "1",
    }
    result = subprocess.run(
        [sys.executable, "-B", "-m", "scrape_goat", "engines", "--json"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    rows = json.loads(result.stdout)["engines"]
    assert [row["name"] for row in rows] == list(NAMES)
    assert not list(home.glob(".scrape_goat*"))


def test_mcp_inventory_never_constructs_router_or_caches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("MCP inventory must not construct a router or a cache")

    monkeypatch.setattr(ScrapeRouter, "__post_init__", forbidden)
    for cache_type in (session.SessionCache, session.RungCache, session.RobotsCache):
        monkeypatch.setattr(cache_type, "__init__", forbidden)
    home = tmp_path / "unused-home"
    monkeypatch.setattr(Path, "home", lambda: home)

    tool = create_mcp_server()._tool_manager._tools["engines"]
    payload = asyncio.run(tool.run({}))

    assert [row["name"] for row in payload["engines"]] == list(NAMES)
    assert not home.exists()


def test_original_curl_cffi_fresh_uses_only_owned_cache_and_local_html(
    local_site: str, tmp_path: Path
) -> None:
    if not engines.HAS_CURL_CFFI:
        pytest.skip("curl_cffi missing: original-engine workflow remains unverified")
    cache = tmp_path / "cache"
    deferred = {name: "Not admitted in this local engine check" for name in NAMES[0:1] + NAMES[2:]}
    router = ScrapeRouter(
        cache_dir=cache,
        proxy=None,
        user_agent="",
        timeout=5,
        respect_robots=True,
        respect_crawl_delay=False,
        deferred_engines=deferred,
    )

    result = router.get(f"{local_site}/", force_fresh=True)

    assert isinstance(result, ScrapeResult)
    assert result.ok and result.status_code == 200
    assert result.source == "curl_cffi_fresh"
    assert result.parsed is not None
    assert "scrape-goat fixture" in result.parsed.text
    assert [attempt.engine for attempt in result.retry_history] == ["curl_cffi_fresh"]
    assert result.retry_history[0].error is None
    assert all(
        owned._dir == cache
        for owned in (router._session_cache, router._rung_cache, router._robots_cache)
    )
    assert list(cache.glob("robots_*.json"))


def _contained_environment(root: Path) -> dict[str, str]:
    env = {key: os.environ[key] for key in FORWARDED_ENV if key in os.environ}
    state = root / "process-state"
    for name in ("home", "localappdata", "appdata", "sessions", "temp"):
        (state / name).mkdir(parents=True, exist_ok=True)
    env.update(
        {
            "HOME": str(state / "home"),
            "USERPROFILE": str(state / "home"),
            "LOCALAPPDATA": str(state / "localappdata"),
            "APPDATA": str(state / "appdata"),
            "SCRAPE_GOAT_SESSION_DIR": str(state / "sessions"),
            "TEMP": str(state / "temp"),
            "TMP": str(state / "temp"),
            "TMPDIR": str(state / "temp"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHON_DOTENV_DISABLED": "1",
            "PYTHONIOENCODING": "utf-8",
            "SCRAPE_GOAT_LIVE": "0",
            "SCRAPE_GOAT_PROFILE_LOCAL_BROWSER": "0",
            "CLOAKBROWSER_AUTO_UPDATE": "false",
            "SCRAPE_GOAT_MCP_TRANSPORT": "stdio",
            "SCRAPE_GOAT_RESPECT_ROBOTS": "1",
            "SCRAPE_GOAT_RESPECT_CRAWL_DELAY": "0",
        }
    )
    return env


@pytest.fixture
def delayed_site():
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            started.set()
            release.wait(timeout=30)
            body = b"<html><body>delayed fixture</body></html>"
            with contextlib.suppress(BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            finished.set()

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/slow", started, release, finished
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_bounded_request_validation_before_effects(monkeypatch, tmp_path):
    cache = tmp_path / "owned-cache"
    cache.mkdir()

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("invalid bounded arguments must fail before router construction")

    monkeypatch.setattr("scrape_goat.cli.ScrapeRouter", forbidden)
    for value in (True, 0, 3):
        with pytest.raises(ValueError, match="max_tier"):
            run(
                "http://127.0.0.1/",
                max_tier=value,
                cache_dir=str(cache),
                session="none",
            )
    for value in ("relative-cache", str(tmp_path / "missing")):
        with pytest.raises(ValueError, match="cache_dir"):
            run("http://127.0.0.1/", max_tier=1, cache_dir=value, session="none")
    with pytest.raises(ValueError, match="userinfo"):
        run(
            "http://user:secret@127.0.0.1/",
            max_tier=1,
            cache_dir=str(cache),
            session="none",
        )
    with pytest.raises(ValueError, match="tier"):
        run(
            "http://127.0.0.1/",
            max_tier=1,
            tier=2,
            cache_dir=str(cache),
            session="none",
        )
    assert list(cache.iterdir()) == []
    assert (
        _validate_bounded_request(
            "http://127.0.0.1/",
            2,
            cache,
            session="none",
            session_scope=None,
            require_auth=False,
            tier=2,
        )
        == cache
    )
    for timeout in (True, 0, -1, float("nan"), float("inf"), 301):
        with pytest.raises(ValueError, match="request_timeout"):
            worker._validate_request("http://127.0.0.1/", 1, cache, timeout, {})
    with pytest.raises(ValueError, match="64 KiB"):
        asyncio.run(
            worker.run_anonymous_request(
                "http://127.0.0.1/" + ("x" * (70 * 1024)),
                max_tier=1,
                cache_dir=str(cache),
                request_timeout=60,
                options={},
            )
        )
    assert list(cache.iterdir()) == []


def test_bounded_session_refusal_before_profile_access(monkeypatch, tmp_path):
    cache = tmp_path / "owned-cache"
    cache.mkdir()

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("anonymous bounded refusal must precede profile/cache access")

    monkeypatch.setattr(ProfileStore, "resolve", forbidden)
    monkeypatch.setattr("scrape_goat.cli.ScrapeRouter", forbidden)
    for options in (
        {"session": "ask"},
        {"session": "auto"},
        {"session": "work"},
        {"session": "none", "require_auth": True},
        {"session": "none", "session_scope": "task"},
    ):
        with pytest.raises(SessionInteractionRequired):
            run(
                "http://127.0.0.1/",
                max_tier=1,
                cache_dir=str(cache),
                **options,
            )
    tool = create_mcp_server()._tool_manager._tools["scrape"]
    result = asyncio.run(
        tool.run(
            {
                "url": "http://127.0.0.1/",
                "max_tier": 1,
                "cache_dir": str(cache),
                "session": "auto",
            }
        )
    )
    assert result["interaction_required"] is True
    assert not list(cache.iterdir())


@pytest.mark.parametrize("max_tier", [1, 2])
def test_http_ceiling_excludes_all_higher_and_cached_engines(
    monkeypatch, max_tier: int, local_site: str, tmp_path: Path
) -> None:
    cache = tmp_path / f"cache-{max_tier}"
    cache.mkdir()
    original = list(router_module.ENGINES)
    forbidden = []
    for name, function in original:
        if engines.ENGINE_TIER[name] > max_tier:

            def denied(*_args: object, _name: str = name, **_kwargs: object) -> Any:
                pytest.fail(f"excluded engine {_name} was invoked")

            forbidden.append((name, denied))
        else:
            forbidden.append((name, function))
    monkeypatch.setattr(router_module, "ENGINES", forbidden)
    router = ScrapeRouter(
        cache_dir=cache,
        proxy=None,
        user_agent="",
        session="none",
        max_tier=max_tier,
        classifier_level=max_tier,
        respect_robots=False,
        deferred_engines={"scrapling": "existing caller deferral"},
    )
    domain = f"127.0.0.1:{urlparse(local_site).port}"
    synthetic_cookie = [{"name": "fixture", "value": "bounded", "domain": "127.0.0.1"}]
    router._rung_cache.save(domain, "scrapling", synthetic_cookie, "synthetic")
    if max_tier == 1:
        router._rung_cache.save(domain, "curl_cffi_fresh", synthetic_cookie, "synthetic")
        router._session_cache.save(domain, synthetic_cookie, "synthetic")
    result = router.get(local_site + "/echo-cookie")
    assert isinstance(result, ScrapeResult) and result.ok
    assert result.source == ("curl_cffi_cached" if max_tier == 1 else "curl_cffi_fresh")
    assert [item.tier for item in result.retry_history] == [max_tier]
    assert all(
        router.deferred_engines[name].startswith("Outside anonymous HTTP ceiling")
        for name, tier in engines.ENGINE_TIER.items()
        if tier > max_tier and name != "scrapling"
    )
    assert router.deferred_engines["scrapling"] == "existing caller deferral"

    rejected = ScrapeRouter(
        cache_dir=cache,
        proxy=None,
        user_agent="",
        session="none",
        max_tier=2,
        respect_robots=False,
    ).get("https://www.cloudflare.com/")
    assert not rejected.ok
    assert rejected.error is not None
    assert "anonymous HTTP ceiling" in rejected.error.message


def test_bounded_cli_success_and_typed_failure(local_site: str, tmp_path: Path) -> None:
    cache = tmp_path / "cli-cache"
    cache.mkdir()
    env = _contained_environment(tmp_path)
    command = [
        sys.executable,
        "-I",
        "-B",
        "-m",
        "scrape_goat",
        "scrape",
        local_site + "/page",
        "--session",
        "none",
        "--max-tier",
        "2",
        "--cache-dir",
        str(cache),
        "--force-fresh",
        "--timeout",
        "4",
        "--json",
    ]
    success = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
        check=False,
    )
    assert success.returncode == 0, success.stderr
    payload = json.loads(success.stdout)
    assert payload["ok"] and payload["status_code"] == 200
    assert payload["source"] == "curl_cffi_fresh"
    assert payload["parsed"]["title"] == "Fixture"
    assert payload["cookies"] == []
    assert [item["tier"] for item in payload["retry_history"]] == [2]

    denied = subprocess.run(
        [*command[:6], local_site + "/private", *command[7:]],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=45,
        check=False,
    )
    assert denied.returncode == 2, denied.stderr
    denial = json.loads(denied.stdout)
    assert not denial["ok"] and denial["source"] == "blocked-by-robots"
    missing_session = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "scrape_goat",
            "scrape",
            local_site + "/page",
            "--max-tier",
            "2",
            "--cache-dir",
            str(cache),
            "--json",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert missing_session.returncode == 6
    assert json.loads(missing_session.stdout)["interaction_required"] is True


def test_bounded_mcp_schema_and_dispatch(local_site: str, tmp_path: Path) -> None:
    cache = tmp_path / "mcp-cache"
    cache.mkdir()
    server = create_mcp_server()
    tool = server._tool_manager._tools["scrape"]
    schema = tool.parameters["properties"]
    assert {"max_tier", "cache_dir", "request_timeout"} <= schema.keys()
    assert schema["max_tier"]["anyOf"][0]["minimum"] == 1
    assert schema["max_tier"]["anyOf"][0]["maximum"] == 2

    async def dispatch() -> tuple[dict[str, Any], Exception | None]:
        result = await tool.run(
            {
                "url": local_site + "/page",
                "max_tier": 2,
                "cache_dir": str(cache),
                "session": "none",
                "request_timeout": 15.0,
                "force_fresh": True,
                "no_respect_robots": True,
                "timeout": 4,
            }
        )
        invalid: Exception | None = None
        try:
            await tool.run(
                {
                    "url": local_site + "/",
                    "max_tier": True,
                    "cache_dir": str(cache),
                    "session": "none",
                }
            )
        except Exception as exc:
            invalid = exc
        timeout_without_bound = await tool.run({"url": local_site + "/", "request_timeout": 1.0})
        assert timeout_without_bound["error"]["type"] == "ValueError"
        return result, invalid

    result, invalid = asyncio.run(dispatch())
    assert result["ok"] and result["source"] == "curl_cffi_fresh"
    assert result["parsed"]["title"] == "Fixture"
    assert invalid is not None and "valid integer" in str(invalid)


def test_bounded_mcp_stdio_success_and_denial(local_site: str, tmp_path: Path) -> None:
    cache = tmp_path / "stdio-cache"
    cache.mkdir()
    env = _contained_environment(tmp_path)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-B", "-m", "scrape_goat.mcp_server"],
        cwd=ROOT,
        env=env,
    )

    async def call() -> None:
        async with asyncio.timeout(45):
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as client:
                    await client.initialize()
                    tools = await client.list_tools()
                    scrape = next(tool for tool in tools.tools if tool.name == "scrape")
                    assert {"max_tier", "cache_dir", "request_timeout"} <= set(
                        scrape.inputSchema["properties"]
                    )
                    args = {
                        "url": local_site + "/page",
                        "session": "none",
                        "max_tier": 2,
                        "cache_dir": str(cache),
                        "request_timeout": 15.0,
                        "force_fresh": True,
                        "timeout": 4,
                    }
                    page = _stdio_payload(await client.call_tool("scrape", args))
                    assert page["ok"] and page["source"] == "curl_cffi_fresh"
                    assert page["parsed"]["title"] == "Fixture"
                    denied = _stdio_payload(
                        await client.call_tool(
                            "scrape",
                            {**args, "url": local_site + "/private"},
                        )
                    )
                    assert not denied["ok"]
                    assert denied["source"] == "blocked-by-robots"

    asyncio.run(call())


def _stdio_payload(result: Any) -> dict[str, Any]:
    assert result.isError is False
    if result.structuredContent is not None:
        return result.structuredContent
    text = next(item.text for item in result.content if isinstance(item, TextContent))
    return json.loads(text)


def test_worker_deadline_kills_and_reaps(monkeypatch, delayed_site, tmp_path: Path) -> None:
    url, started, release, _finished = delayed_site
    cache = tmp_path / "worker-cache"
    cache.mkdir()
    original = asyncio.create_subprocess_exec
    processes = []

    async def capture(*args: object, **kwargs: object):
        process = await original(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", capture)

    async def request() -> dict[str, Any]:
        task = asyncio.create_task(
            worker.run_anonymous_request(
                url,
                max_tier=2,
                cache_dir=str(cache),
                request_timeout=12,
                options={"timeout": 30, "respect_robots": False},
            )
        )
        assert await asyncio.to_thread(started.wait, 10)
        result = await task
        assert release.is_set() is False
        return result

    result = asyncio.run(request())
    release.set()
    assert result["ok"] is False and result["error"]["type"] == "RequestTimeoutError"
    assert len(processes) == 1 and processes[0].returncode is not None
    assert processes[0].stdout.at_eof() and processes[0].stderr.at_eof()


def test_worker_cancellation_kills_and_reaps(monkeypatch, delayed_site, tmp_path: Path) -> None:
    url, started, release, _finished = delayed_site
    cache = tmp_path / "cancel-cache"
    cache.mkdir()
    original_spawn = asyncio.create_subprocess_exec
    processes = []

    async def capture(*args: object, **kwargs: object):
        process = await original_spawn(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", capture)
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    original_cleanup = worker._cleanup_process

    async def gated_cleanup(*args: object, **kwargs: object):
        cleanup_started.set()
        await release_cleanup.wait()
        return await original_cleanup(*args, **kwargs)

    monkeypatch.setattr(worker, "_cleanup_process", gated_cleanup)

    async def cancel_request() -> None:
        task = asyncio.create_task(
            worker.run_anonymous_request(
                url,
                max_tier=2,
                cache_dir=str(cache),
                request_timeout=30,
                options={"timeout": 5, "respect_robots": False},
            )
        )
        assert await asyncio.to_thread(started.wait, 10)
        task.cancel()
        await cleanup_started.wait()
        task.cancel()
        task.cancel()
        release_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_request())
    release.set()
    assert len(processes) == 1 and processes[0].returncode is not None
    assert processes[0].stdout.at_eof() and processes[0].stderr.at_eof()

    launch_entered = asyncio.Event()
    continue_launch = asyncio.Event()
    spawned = []

    async def delayed_spawn(*args: object, **kwargs: object):
        launch_entered.set()
        await continue_launch.wait()
        process = await original_spawn(*args, **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", delayed_spawn)
    monkeypatch.setattr(worker, "CLEANUP_SECONDS", 0.01)
    cleanup_entered = asyncio.Event()
    original_cleanup_launch = worker._cleanup_launch

    async def observe_cleanup_launch(launch):
        cleanup_entered.set()
        return await original_cleanup_launch(launch)

    monkeypatch.setattr(worker, "_cleanup_launch", observe_cleanup_launch)

    async def cancel_during_spawn() -> None:
        task = asyncio.create_task(
            worker.run_anonymous_request(
                "http://127.0.0.1/",
                max_tier=1,
                cache_dir=str(cache),
                request_timeout=10,
                options={},
            )
        )
        await launch_entered.wait()
        task.cancel()
        await cleanup_entered.wait()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(continue_launch.wait(), timeout=0.05)
        assert not task.done()
        continue_launch.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_during_spawn())
    assert len(spawned) == 1 and spawned[0].returncode is not None
    assert spawned[0].stdout.at_eof() and spawned[0].stderr.at_eof()


@pytest.mark.parametrize(
    ("code", "expected_type"),
    [
        ("import sys; sys.stdout.write('not-json')", "WorkerProtocolError"),
        ("import sys; sys.stdout.buffer.write(b'x' * (4194304 + 1))", "WorkerOutputLimitError"),
        ("import sys; sys.stderr.buffer.write(b'x' * (65536 + 1))", "WorkerOutputLimitError"),
        ("import sys; sys.stdout.write('{\"ok\":true}'); sys.exit(7)", "WorkerExitError"),
    ],
)
def test_worker_output_and_exit_failures_are_not_success(
    monkeypatch, tmp_path: Path, code: str, expected_type: str
) -> None:
    cache = tmp_path / "failure-cache"
    cache.mkdir()
    original = asyncio.create_subprocess_exec

    async def synthetic(*_args: object, **kwargs: object):
        return await original(
            sys.executable,
            "-I",
            "-B",
            "-c",
            code,
            **kwargs,
        )

    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", synthetic)
    result = asyncio.run(
        worker.run_anonymous_request(
            "http://127.0.0.1/",
            max_tier=1,
            cache_dir=str(cache),
            request_timeout=10,
            options={},
        )
    )
    assert result["ok"] is False
    assert result["error"]["type"] == expected_type
    assert "xxxxx" not in json.dumps(result)


def test_task_state_stays_in_bound_evidence_home(local_site: str, tmp_path: Path, monkeypatch):
    cache = tmp_path / "state-cache"
    cache.mkdir()
    original = asyncio.create_subprocess_exec
    observed = []

    async def capture(*args: object, **kwargs: object):
        observed.append({"cwd": kwargs["cwd"], "env": dict(kwargs["env"])})
        return await original(*args, **kwargs)

    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", capture)
    result = asyncio.run(
        worker.run_anonymous_request(
            local_site + "/page",
            max_tier=2,
            cache_dir=str(cache),
            request_timeout=60,  # Allow cold imports while testing state isolation.
            options={"force_fresh": True, "respect_robots": False, "timeout": 4},
        )
    )
    assert result["ok"] and len(observed) == 1
    child = Path(observed[0]["cwd"])
    assert child.parent == cache and child.is_dir()
    env = observed[0]["env"]
    assert all(
        Path(env[name]) == child for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA")
    )
    assert not {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "OPENAI_API_KEY"} & env.keys()
    assert all(path.is_relative_to(cache) for path in cache.rglob("*"))
    assert not list(cache.rglob("*.sgp"))


def test_worker_launch_deadline_retains_and_reaps_late_child(monkeypatch, tmp_path: Path) -> None:
    cache = tmp_path / "launch-deadline"
    cache.mkdir()
    original_spawn = asyncio.create_subprocess_exec
    original_cleanup = worker._cleanup_launch
    entered, release, cleaning = asyncio.Event(), asyncio.Event(), asyncio.Event()
    spawned = []

    async def delayed_spawn(*args: object, **kwargs: object):
        entered.set()
        await release.wait()
        process = await original_spawn(*args, **kwargs)
        spawned.append(process)
        return process

    async def observe_cleanup(launch):
        cleaning.set()
        return await original_cleanup(launch)

    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", delayed_spawn)
    monkeypatch.setattr(worker, "_cleanup_launch", observe_cleanup)

    async def request() -> dict[str, Any]:
        task = asyncio.create_task(
            worker.run_anonymous_request(
                "http://127.0.0.1/",
                max_tier=1,
                cache_dir=str(cache),
                request_timeout=0.05,
                options={},
            )
        )
        try:
            await asyncio.wait_for(entered.wait(), 5)
            await asyncio.wait_for(cleaning.wait(), 5)
            assert not task.done()
            release.set()
            return await asyncio.wait_for(task, 10)
        finally:
            release.set()
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    result = asyncio.run(request())
    assert result["error"]["type"] == "RequestTimeoutError"
    assert len(spawned) == 1 and spawned[0].returncode is not None
    assert spawned[0].stdout.at_eof() and spawned[0].stderr.at_eof()


def test_worker_overflow_terminates_running_child(monkeypatch, tmp_path: Path) -> None:
    cache = tmp_path / "overflow-live"
    cache.mkdir()
    original_spawn = asyncio.create_subprocess_exec
    spawned = []
    code = (
        "import sys,time; sys.stderr.buffer.write(b'x'*65537); sys.stderr.flush(); time.sleep(30)"
    )

    async def synthetic(*_args: object, **kwargs: object):
        process = await original_spawn(sys.executable, "-I", "-B", "-c", code, **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", synthetic)

    async def request() -> dict[str, Any]:
        return await asyncio.wait_for(
            worker.run_anonymous_request(
                "http://127.0.0.1/",
                max_tier=1,
                cache_dir=str(cache),
                request_timeout=30,
                options={},
            ),
            10,
        )

    result = asyncio.run(request())
    assert result["error"]["type"] == "WorkerOutputLimitError"
    assert "xxxxx" not in json.dumps(result)
    assert len(spawned) == 1 and spawned[0].returncode is not None
    assert spawned[0].stdout.at_eof() and spawned[0].stderr.at_eof()


def test_worker_cancellation_during_timeout_cleanup_propagates(monkeypatch, tmp_path: Path) -> None:
    cache = tmp_path / "cancel-timeout-cleanup"
    cache.mkdir()
    original_spawn = asyncio.create_subprocess_exec
    original_cleanup = worker._cleanup_process
    cleaning, release = asyncio.Event(), asyncio.Event()
    spawned = []

    async def synthetic(*_args: object, **kwargs: object):
        process = await original_spawn(
            sys.executable, "-I", "-B", "-c", "import time; time.sleep(30)", **kwargs
        )
        spawned.append(process)
        return process

    async def gated_cleanup(*args: object, **kwargs: object):
        cleaning.set()
        await release.wait()
        return await original_cleanup(*args, **kwargs)

    monkeypatch.setattr(worker.asyncio, "create_subprocess_exec", synthetic)
    monkeypatch.setattr(worker, "_cleanup_process", gated_cleanup)

    async def request() -> None:
        task = asyncio.create_task(
            worker.run_anonymous_request(
                "http://127.0.0.1/",
                max_tier=1,
                cache_dir=str(cache),
                request_timeout=1,
                options={},
            )
        )
        try:
            await asyncio.wait_for(cleaning.wait(), 10)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 10)
        finally:
            release.set()
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    asyncio.run(request())
    assert len(spawned) == 1 and spawned[0].returncode is not None
    assert spawned[0].stdout.at_eof() and spawned[0].stderr.at_eof()
