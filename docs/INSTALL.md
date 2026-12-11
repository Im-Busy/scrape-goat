# Install and verify scrape-goat

Use Python 3.13 or later and run the commands below from a source checkout.
Package-index commands require a published release; source version metadata
does not prove that PyPI or a container image is available.

## Source checkout

```bash
uv sync --group dev
uv run scrape-goat version
uv run scrape-goat engines --json
uv run scrape-goat scrape https://example.com --json
```

The base environment includes curl_cffi, Scrapling, parsing libraries, and MCP.
Install the optional SeleniumBase and CloakBrowser clients with:

```bash
uv sync --group dev --extra browser
```

`--extra all` is an alias for the same optional clients. No browser download or
Byparr startup is performed by these commands. If a running MCP process holds
Windows console executables open, stop that process deliberately before a
normal sync. For checks in an already prepared environment, use
`uv run --no-sync python -m pytest`; do not assume `--no-sync` installs changes.

## Published package (when available)

| Consumer | Install or run |
|----------|----------------|
| uv project | `uv add scrape-goat` |
| pip environment | `pip install scrape-goat` |
| Standalone CLI | `uv tool install scrape-goat` or `pipx install scrape-goat` |
| One-off CLI | `uvx scrape-goat scrape https://example.com --json` |
| MCP server | `uvx --from scrape-goat scrape-goat-mcp` |
| Optional browser clients | `uv add "scrape-goat[browser]"` |

For editable development from a checkout, use `uv sync`; it installs this
project into the project environment. Run commands through `uv run` to avoid
mixing the project environment with an unrelated global installation.

## Browser and service prerequisites

`engines --json` reports `installed` for Python imports and `readiness` as
`not_checked` or `unavailable`. It deliberately does not download binaries,
launch browsers, or probe Byparr.
For tier 6, `installed: true` means only that the `requests` client imports; it
does not mean the separately managed Byparr service is installed, running, or
reachable.

| Tier | Runtime requirement | Evidence of readiness |
|------|---------------------|-----------------------|
| 1-2 | curl_cffi and network access | Direct HTTP fixture fetch with cookies |
| 3 | Scrapling's Patchright-compatible Chromium binary | Direct Scrapling fetch that renders the fixture JavaScript |
| 4 | Chrome and a matching SeleniumBase driver | Direct SeleniumBase fetch with a navigation HTTP status |
| 5 | CloakBrowser's Chromium binary | Direct CloakBrowser fetch that renders JavaScript |
| 6 | A running Byparr service implementing the FlareSolverr-compatible API | A successful `request.get` response from that service |

For the installed Scrapling/Patchright dependency, a missing Chromium error
identifies the expected executable. Install it explicitly when needed:

```bash
uv run patchright install chromium
```

This is a potentially large download. SeleniumBase and CloakBrowser can also
download or update browser components when launched. Provision those runtimes
explicitly in deployment images rather than relying on first-request setup.
On Linux, install the browser's OS dependencies as well. Platform support for
each upstream browser build must be checked separately; a pure-Python wheel
does not guarantee browser support on every CPU/OS combination.

### Byparr

Start the optional tier-6 sidecar from this checkout:

```bash
docker compose up -d byparr
docker compose logs byparr
```

The [Compose file](../docker-compose.yml) uses the upstream Byparr image pinned
by digest and publishes port 8191 on loopback only. It does not package the
Python library or MCP server. Stop only this
sidecar with `docker compose stop byparr`. See the
[upstream project](https://github.com/ThePhaseless/Byparr) for image support and
proxy configuration. A running container alone is not evidence of a successful scrape.

The default API endpoint is `http://localhost:8191/v1`. For a different endpoint:

```python
from scrape_goat import ScrapeRouter

router = ScrapeRouter(byparr_url="http://localhost:8191/v1", classifier_level=6)
result = router.get("https://example.com", force_fresh=True)
print(result.ok, result.retry_history)
```

The API receives `cmd: request.get`, `url`, and `maxTimeout` in milliseconds.
The HTTP response wait allows the requested timeout plus a bounded 30 seconds
for browser startup and response delivery. It is not an overall scrape deadline.
An unavailable or non-ok service returns a structured failure. There is no
hidden curl fallback. A service health endpoint alone does not prove browser
rendering works; verify a real `request.get` response.

## Verification

```bash
uv run pytest
uv run quality-gate/scripts/run-eval.py
```

The default suite uses local HTTP fixtures and SDK doubles. It also launches
an isolated stdio MCP subprocess to verify initialization and all three tools.
Live browser/service tests are opt-in and never start Docker or intentionally
install binaries.
Browser subprocesses use pytest temporary working directories so SDK cleanup
cannot remove a checkout's existing `downloaded_files` directory.

PowerShell:

```powershell
$env:SCRAPE_GOAT_LIVE = '1'
$env:SCRAPE_GOAT_LIVE_BYPARR_TARGET = 'host.docker.internal'
uv run --no-sync python -m pytest tests/scrape_goat/test_live_engines.py -s
```

On other shells, set the same environment variables before running pytest.
The Byparr target must resolve from inside the container to the fixture server.
Docker Desktop commonly provides `host.docker.internal`; Linux deployments may
need a host-gateway mapping. A direct engine pass proves that engine fetched
the fixture; success after escalation does not.

## Troubleshooting

| Symptom | Action |
|---------|--------|
| CLI not on PATH | Use `uv run scrape-goat` in the checkout, or inspect `uv tool dir --bin` for a tool install. |
| Python import fails | Install the package in the environment that runs the script; a tool install is isolated from project imports. |
| Installed client, missing browser | Follow the executable/install hint in `EngineNotAvailableError`; rerun the direct probe after setup. |
| Byparr connection refused | Start the separately managed service and verify the configured endpoint. |
| Timeout exceeds the requested seconds | The value is per engine operation, not an overall deadline. Browser startup, robots.txt, challenge waits, teardown and escalation add time. |
| TLS validation failure | Check the system clock, CA bundle and proxy configuration; do not disable verification. |
| Windows DLL import failure | Check the upstream package's architecture and Visual C++ runtime prerequisites. |
| MCP only fails on a browser tier | Restart the MCP process after source changes, then verify browser/service prerequisites. The tool runs the router off the MCP event loop. |

Include the exact command, version, engine inventory, `source`, `retry_history`,
OS and Python version in a bug report. Redact cookies, proxy credentials and
private page content. See [../SUPPORT.md](../SUPPORT.md) and
[../SECURITY.md](../SECURITY.md).
