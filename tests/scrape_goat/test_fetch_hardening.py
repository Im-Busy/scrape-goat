"""Count sends at loopback servers and simulate owned browser teardown."""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from scrape_goat import ScrapeRouter, cli, mcp_server
from scrape_goat import _browser_worker as browser_worker
from scrape_goat import _mcp_worker as mcp_worker
from scrape_goat._outcome import CleanupDiagnostic

ROOT = Path(__file__).resolve().parents[2]


class Site(NamedTuple):
    url: str
    requests: list[tuple[str, float]]
    routes: dict[str, tuple[int, bytes, str | None]]


@pytest.fixture
def sites():
    servers = []
    threads = []

    def start():
        hits = []
        routes = {
            "/robots.txt": (200, b"User-agent: *\nDisallow: /private\nCrawl-delay: 0.05\n", None),
            "/redirect": (302, b"", "/page"),
            "/denied-redirect": (302, b"", "/private"),
            "/page": (200, b"<html><title>Fixture</title>ok</html>", None),
            "/failure": (503, b"", None),
        }

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append((self.path, time.monotonic()))
                status, body, destination = routes.get(self.path, (404, b"", None))
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                if destination is not None:
                    self.send_header("Location", destination)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append(server)
        threads.append(thread)
        return Site(f"http://127.0.0.1:{server.server_port}", hits, routes)

    try:
        yield start(), start()
    finally:
        for server, thread in zip(servers, threads, strict=True):
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def paths(site):
    return [path for path, _ in site.requests]


def bounded(tmp_path, **kwargs):
    return ScrapeRouter(session="none", cache_dir=tmp_path, max_tier=2, **kwargs)


def point_proxy_at(sink, monkeypatch):
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "SCRAPE_GOAT_PROXY"):
        monkeypatch.setenv(var, sink.url)
    monkeypatch.setenv("NO_PROXY", "")


def test_bounded_robots_crawl_delay_and_ambient_proxy(sites, tmp_path, monkeypatch):
    target, sink = sites
    point_proxy_at(sink, monkeypatch)
    monkeypatch.setenv("SCRAPE_GOAT_RESPECT_ROBOTS", "0")
    result = bounded(tmp_path, respect_robots=False, respect_crawl_delay=False).get(
        target.url + "/page"
    )
    assert result.content_valid and result.cleanup_confirmed is None
    assert paths(target) == ["/robots.txt", "/page"]
    assert target.requests[1][1] - target.requests[0][1] >= 0.035
    assert not paths(sink)
    with pytest.raises(ValueError, match="outbound proxy"):
        bounded(tmp_path, proxy=sink.url)


@pytest.mark.parametrize(
    ("path", "options", "expected", "error_type"),
    [
        ("/page", {"max_requests": 1}, ["/robots.txt"], "RequestBudgetError"),
        ("/redirect", {}, ["/robots.txt", "/redirect"], "RedirectPolicyError"),
        (
            "/redirect",
            {"max_redirects": 1, "max_requests": 3},
            ["/robots.txt", "/redirect", "/page"],
            None,
        ),
        (
            "/denied-redirect",
            {"max_redirects": 1, "max_requests": 3},
            ["/robots.txt", "/denied-redirect"],
            "RobotsDeniedError",
        ),
        ("/failure", {"classifier_level": 1}, ["/robots.txt", "/failure"], "HttpError"),
        (
            "/failure",
            {"classifier_level": 1, "max_retries": 1, "max_requests": 3},
            ["/robots.txt", "/failure", "/failure"],
            "HttpError",
        ),
        (
            "/failure",
            {"tier_ceiling": 1, "classifier_level": 1, "max_retries": 1, "max_requests": 3},
            ["/robots.txt", "/failure"],
            "HttpError",
        ),
    ],
)
def test_exact_sends(sites, tmp_path, path, options, expected, error_type):
    target, _ = sites
    result = bounded(tmp_path, **options).get(target.url + path)
    assert paths(target) == expected
    if error_type:
        assert not result.content_valid and type(result.error).__name__ == error_type
    else:
        assert result.content_valid


def test_robots_unknown_and_cross_origin_redirect(sites, tmp_path):
    target, sink = sites
    target.routes["/robots.txt"] = (503, b"", None)
    result = bounded(tmp_path).get(target.url + "/page")
    assert type(result.error).__name__ == "RobotsUnknownError"
    assert paths(target) == ["/robots.txt"]
    target.requests.clear()
    target.routes["/robots.txt"] = (404, b"", None)
    target.routes["/redirect"] = (302, b"", sink.url + "/page")
    result = bounded(tmp_path, max_redirects=1, max_requests=3).get(target.url + "/redirect")
    assert type(result.error).__name__ == "RedirectPolicyError"
    assert paths(target) == ["/robots.txt", "/redirect"]
    assert not paths(sink)


def test_cli_rejects_classifier_above_bounded_ceiling(sites, tmp_path, capsys) -> None:
    target, _ = sites
    code = cli.cli_main(
        [
            "scrape",
            target.url + "/page",
            "--tier",
            "2",
            "--classifier-level",
            "6",
            "--max-tier",
            "2",
            "--session",
            "none",
            "--cache-dir",
            str(tmp_path),
        ]
    )
    assert code == cli.EXIT_BAD_ARGS
    assert "classifier_level must be an integer from 1 to max_tier" in capsys.readouterr().err
    assert not paths(target)


def test_cli_subprocess_uses_exact_budget(sites, tmp_path, monkeypatch):
    target, sink = sites
    point_proxy_at(sink, monkeypatch)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "scrape_goat",
            "scrape",
            target.url + "/redirect",
            "--session",
            "none",
            "--max-tier",
            "2",
            "--max-requests",
            "3",
            "--max-redirects",
            "1",
            "--cache-dir",
            str(tmp_path),
            "--json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    outcome = json.loads(result.stdout)
    assert outcome["content_valid"] and outcome["cleanup_confirmed"] is None
    assert outcome["worker_reusable"] is False
    assert paths(target) == ["/robots.txt", "/redirect", "/page"]
    assert not paths(sink)


def test_mcp_stdio_uses_exact_budget(sites, tmp_path, monkeypatch):
    target, sink = sites
    point_proxy_at(sink, monkeypatch)

    async def check():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-I", "-B", "-m", "scrape_goat.mcp_server"],
            cwd=tmp_path,
            env=dict(os.environ),
        )
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                return await client.call_tool(
                    "scrape",
                    {
                        "url": target.url + "/redirect",
                        "session": "none",
                        "max_tier": 2,
                        "max_requests": 2,
                        "max_redirects": 1,
                        "cache_dir": str(tmp_path),
                    },
                )

    response = asyncio.run(asyncio.wait_for(check(), timeout=30))
    assert not response.isError
    payload = response.structuredContent
    assert payload["content_valid"] is False and payload["cleanup_confirmed"] is True
    assert payload["error"]["type"] == "RequestBudgetError"
    assert paths(target) == ["/robots.txt", "/redirect"]
    assert not paths(sink)


@pytest.mark.parametrize("valid", [True, False])
@pytest.mark.parametrize("surface", ["cli", "mcp"])
def test_cleanup_qualification_through_public_entry_points(
    monkeypatch, sites, tmp_path, capsys, valid, surface
):
    target, _ = sites
    import scrape_goat.router as router_module

    synthetic = r"""
import sys, time, urllib.request
from scrape_goat import engines
from scrape_goat._browser_worker import child_main, engine_error
from scrape_goat._outcome import close_browser, publish
from scrape_goat.errors import HttpError

def close():
    if sys.argv[2] == "cli":
        time.sleep(60)
    else:
        raise RuntimeError("private-cookie-value")

def fetch(url, **options):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url) as response:
            content = response.read().decode()
        if sys.argv[1] == "False":
            raise HttpError(url, 3, "scrapling", "private-cookie-value", 422)
        result = {"html": content, "status_code": 200}
        publish({"result": result})
        return result
    except HttpError as error:
        publish({"error": engine_error(error)})
        raise
    finally:
        close_browser(close)

engines.ENGINES = [("scrapling", fetch)]
child_main()
"""
    monkeypatch.setattr(
        browser_worker, "_ARGV", [sys.executable, "-I", "-B", "-c", synthetic, str(valid), surface]
    )
    if surface == "cli":
        monkeypatch.setattr(browser_worker, "CLEANUP_SECONDS", 0.5)
    assert router_module._LOCAL_BROWSER_CALLS["scrapling"]
    url = target.url + "/page"
    if surface == "cli":
        code = cli.cli_main(
            [
                "scrape",
                url,
                "--session",
                "none",
                "--classifier-level",
                "3",
                "--cache-dir",
                str(tmp_path),
                "--no-respect-robots",
                "--json",
            ]
        )
        assert code == (0 if valid else cli.EXIT_NETWORK)
        payload = json.loads(capsys.readouterr().out)
    else:
        tool = mcp_server.create_mcp_server()._tool_manager._tools["scrape"].fn
        payload = asyncio.run(
            tool(
                url,
                session="none",
                classifier_level=3,
                cache_dir=str(tmp_path),
                no_respect_robots=True,
            )
        )
    assert payload["ok"] is payload["content_valid"] is valid
    assert payload["cleanup_confirmed"] is False and payload["worker_reusable"] is False
    diag = payload["cleanup_diagnostics"]
    assert diag["code"] == ("cleanup_timeout" if surface == "cli" else "close_failed")
    assert diag["engine"] == "scrapling" and diag["exit_observed"]
    assert all(character in "0123456789abcdef" for character in diag["worker_id"])
    assert paths(target) == ["/page"]
    assert "private-cookie-value" not in json.dumps(payload)
    if not valid:
        assert payload["error"]["type"] == "HttpError"


def test_help_does_not_construct_a_router_or_start_a_worker(monkeypatch):
    monkeypatch.setattr(cli, "ScrapeRouter", lambda *_a, **_kw: pytest.fail("router started"))
    monkeypatch.setattr(
        browser_worker.subprocess, "Popen", lambda *_a, **_kw: pytest.fail("spawned")
    )
    assert cli.cli_main(["scrape", "--help"]) == 0


def test_bounded_mcp_uses_flushed_content_when_child_exits_abnormally(monkeypatch, tmp_path):
    monkeypatch.setattr(
        mcp_worker,
        "_CHILD_BOOTSTRAP",
        "import sys; sys.stdin.buffer.read(); "
        'print(\'{"ok":true,"status_code":200,"html":"qualified"}\', flush=True); sys.exit(3)',
    )
    result = asyncio.run(
        mcp_worker.run_anonymous_request(
            "http://localhost/page",
            max_tier=2,
            cache_dir=str(tmp_path),
            request_timeout=15,
            options={},
        )
    )
    assert result["content_valid"] and result["html"] == "qualified"
    assert result["cleanup_confirmed"] is False and result["worker_reusable"] is False
    assert result["cleanup_diagnostics"]["code"] == "worker_exit"
