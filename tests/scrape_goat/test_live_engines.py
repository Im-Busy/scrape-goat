"""Opt-in runtime checks: SCRAPE_GOAT_LIVE=1 uv run --no-sync python -m pytest ...

No binary installation, driver update, or sidecar startup is allowed here.
Byparr needs a running service and SCRAPE_GOAT_LIVE_BYPARR_TARGET pointing at
the fixture's container-reachable host (usually host.docker.internal).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest
from conftest import FixtureHandler

pytestmark = pytest.mark.skipif(
    os.environ.get("SCRAPE_GOAT_LIVE") != "1", reason="explicit live runtime check only"
)


@pytest.mark.parametrize(
    "engine",
    ["curl_cffi_cached", "curl_cffi_fresh", "scrapling", "seleniumbase", "cloakbrowser", "byparr"],
)
def test_live_engine(engine: str, local_site: str, tmp_path: Path) -> None:
    url = local_site + "/page"
    server = None
    thread = None
    if engine == "byparr":
        host = os.environ.get("SCRAPE_GOAT_LIVE_BYPARR_TARGET", "127.0.0.1")
        # The optional Docker test requires a container-reachable ephemeral socket.
        server = ThreadingHTTPServer(("", 0), FixtureHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://{host}:{server.server_port}/page"
    env = {**os.environ, "CLOAKBROWSER_AUTO_UPDATE": "false"}
    try:
        child = subprocess.Popen(
            [sys.executable, str(Path(__file__)), engine, url],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            cwd=tmp_path,  # SeleniumBase may create/delete downloaded_files in its CWD.
        )
        try:
            stdout, stderr = child.communicate(timeout=45)
        except subprocess.TimeoutExpired:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], check=False)
            else:
                child.kill()
            child.communicate()
            pytest.fail(f"{engine}: exceeded 45s live-probe watchdog")
        print(f"{engine}: {stdout.strip()}")
        assert child.returncode == 0, f"{engine}: {stdout}\n{stderr}"
        payload = json.loads(stdout.strip().splitlines()[-1])
        assert payload["ok"] is True
        assert payload["status_code"] == 200
        assert payload["fixture"] is True
        assert any(cookie["name"] == "fixture" for cookie in payload["cookies"])
        if engine in {"scrapling", "seleniumbase", "cloakbrowser", "byparr"}:
            assert payload["rendered"] is True
    finally:
        if server:
            server.shutdown()
            server.server_close()
        if thread:
            thread.join(timeout=5)


def _probe(name: str, url: str) -> int:
    import time

    from scrape_goat.engines import ENGINES

    started = time.monotonic()
    try:
        # SeleniumBase can download a driver during Driver(). Fail rather than
        # silently mutate the installed runtime when its bundled driver is stale.
        with ExitStack() as stack:
            if name == "seleniumbase":
                stack.enter_context(
                    patch(
                        "seleniumbase.console_scripts.sb_install.main",
                        side_effect=RuntimeError("Matching ChromeDriver download required"),
                    )
                )
            if name == "cloakbrowser":
                stack.enter_context(
                    patch(
                        "cloakbrowser.download._download_and_extract",
                        side_effect=FileNotFoundError(
                            "CloakBrowser binary not found; provision it first"
                        ),
                    )
                )
            result = dict(ENGINES)[name](url, timeout=5)
        payload = {
            "ok": True,
            "status_code": result["status_code"],
            "fixture": "scrape-goat fixture" in result["html"],
            "rendered": 'data-rendered="yes"' in result["html"],
            "cookies": result.get("cookies_raw", []),
        }
        code = 0
    except Exception as exc:
        payload = {"ok": False, "error": type(exc).__name__, "message": str(exc)}
        code = 1
    payload["elapsed_seconds"] = round(time.monotonic() - started, 3)
    print(json.dumps(payload), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(_probe(sys.argv[1], sys.argv[2]))
