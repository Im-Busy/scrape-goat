# scrape-goat

Scrape-Goat retrieves pages for callers that are authorized to access them and
returns explicit outcomes when access is denied, rate-limited, or a challenge
is detected. Its default `ScrapeRouter` can escalate across HTTP and browser
engines; an opt-in workflow provides a narrower path for permitted public
pages.

## Quick Start

From a source checkout, install the locked development environment and check
the CLI:

```bash
uv sync --locked --group dev
uv run scrape-goat version
```

To retrieve a permitted JavaScript-rendered page through the opt-in profile:

```python
from scrape_goat.workflow import web_workflow

result = web_workflow().fetch(
    "https://quotes.toscrape.com/js/",
    selector=".quote .text",
    expected_text="Albert Einstein",
    timeout=15,
)

if result.ok:
    print(result.page.url, result.page.status)
    print(result.page.body)
else:
    print(result.reason, result.retest_later)
```

A successful result carries the requested page URL, status and body. A
non-success result carries a reason, terminal flag and provider failures for
review. The saved 41/41 matrix tests handling of its named controlled and
public cases; it does not guarantee access to other sites.

The separate opt-in `scrape_goat.workflow.web_workflow()` profile uses HTTPX,
Requests, and Playwright Chromium for explicitly permitted public pages. It
stops on access denials, rate limits, and recognized challenges. Call it
directly from Python. `ScrapeRouter` remains the default behind the CLI and MCP.
See the [workflow implementation](src/scrape_goat/workflow.py).

The source metadata uses version `0.1.0`, but this remains a pre-release
source checkout and PyPI has no `scrape-goat` release. Install from the
repository until a package release is announced.

See [Support](SUPPORT.md) for contact instructions, [Security](SECURITY.md) for
private vulnerability reports, [Contributing](CONTRIBUTING.md) for local
development, and [Changelog](CHANGELOG.md) for source history. No paid support
or sponsorship program is established; see [Funding](FUNDING.md).

## Install

From the root of an existing source checkout with Python 3.13+ and uv installed:

```bash
uv sync --group dev
uv run scrape-goat version
uv run scrape-goat engines --json
```

The version command checks the CLI entry point. The engine inventory checks
Python imports, not browser binaries or service readiness. Neither command
establishes that a particular site can be fetched.
`engines` calls `ScrapeRouter.engine_status()` without constructing a router
or creating its session, rung, or robots caches. Existing
`router.engine_status()` calls remain supported.

For platform-specific instructions and troubleshooting, see
[docs/INSTALL.md](docs/INSTALL.md).

## Container packaging

The checkout includes a multi-stage `Dockerfile` and a restricted build context.
This definition has not yet been built or exercised. It needs BuildKit, a
compatible Linux Python 3.13 image with `/usr/local/bin/python3.13` and CA
certificates, and a compatible uv image containing `/uv`. Supply both image
references by digest for the same target platform. The builder and runtime use
the same Python image. The default offline build also needs a complete,
compatible uv cache in BuildKit; local availability has not been verified.

For example, after choosing the image references in a shell:

```bash
docker build --build-arg "PYTHON_IMAGE=$PYTHON_IMAGE" \
  --build-arg "UV_IMAGE=$UV_IMAGE" -t scrape-goat:local .
```

The build installs the locked default dependencies, including Scrapling's
Python packages. It does not install or verify browser binaries, SeleniumBase,
CloakBrowser, or a Byparr service. The definition does not enforce an HTTP ceiling:
the normal CLI and MCP escalation behavior remains available. A build that
downloads dependencies requires explicitly setting `UV_OFFLINE=0` and access
to the selected images and package sources.

The definition specifies UID and GID 65532 and creates
`/home/scrape-goat/state` for that user. A mounted state directory must already
be writable by that UID; container state remains in the container unless a
mount is supplied. These commands illustrate the separate CLI and stdio MCP
entries:

```bash
docker run scrape-goat:local engines --json
docker run scrape-goat:local scrape https://example.com --session none \
  --max-tier 2 --cache-dir /home/scrape-goat/state --json
docker run -i --entrypoint /opt/venv/bin/scrape-goat-mcp scrape-goat:local
```

The fetch example makes network requests. To bound an MCP request to the HTTP
tiers, its client must also supply `session="none"`, `max_tier` 1 or 2, and
an existing absolute `cache_dir`. The engine inventory reports Python imports,
not browser or service readiness. A successful image build or fetch has not
been established by the static packaging checks.

## Tier Escalation

| Tier | Engine | Type |
|:----:|--------|------|
| 1 | curl_cffi (cached) | HTTP with TLS impersonation and cached session state |
| 2 | curl_cffi (fresh) | HTTP with TLS impersonation and a fresh session |
| 3 | Scrapling | Browser fetcher with challenge-solving options |
| 4 | SeleniumBase UC | Chrome automation |
| 5 | CloakBrowser | Chromium automation |
| 6 | Byparr | External self-hosted service |

Each engine has an import guard; missing dependencies are recorded in
`retry_history`. The `engines` command reports importable Python clients, not
browser or service readiness.
Anonymous router session/rung state is task-local. Account reuse requires an
explicitly selected or previously bound protected profile. See
[`docs/SESSION-PROFILES.md`](docs/SESSION-PROFILES.md) and
[`engines.py`](src/scrape_goat/engines.py) for the implementations.

## Quick Start

### Python API

```python
from scrape_goat import ScrapeRouter

router = ScrapeRouter()
result = router.get("https://example.com")
if result.ok:
    print(result.html)
```

Check `result.ok` before reading successful response fields. The
[error example](#error-taxonomy) covers both engine failures and robots denial.

### CLI

From the prepared checkout, fetch a URL you have permission to access:

```bash
uv run scrape-goat scrape https://example.com --json
```

This command makes network requests. Check the exit code and returned fields;
do not treat an import check as evidence of a successful scrape.

## Optional dependencies

Tiers 1-3 (`curl_cffi`, `scrapling`) install by default. Tiers 4-5
(SeleniumBase UC, CloakBrowser) require an extra:

```bash
uv sync --extra browser
# `--extra all` selects the same optional engines.
```

Tier 6 uses [ThePhaseless/Byparr](https://github.com/ThePhaseless/Byparr), an
external GPL-3.0 sidecar deployed separately from this MIT-licensed package.
See [docs/INSTALL.md](docs/INSTALL.md) for setup.

Tier 3 also needs a separately installed browser binary. In `engines --json`,
`installed: true` means the relevant Python client imports; for tier 6, this is
only the `requests` client and says nothing about the separately deployed
Byparr service being installed or reachable. `readiness: "not_checked"` means
that no browser launch or service request has been attempted. A direct engine
smoke test is required to verify readiness. A scrape that falls back to
another tier does not prove that the requested tier works.

## Configuration

### Constructor flags

```python
from pathlib import Path

from scrape_goat import ScrapeRouter

router = ScrapeRouter(
    proxy="socks5://localhost:1080",      # SOCKS/HTTP proxy
    byparr_url="http://localhost:8191/v1", # Byparr endpoint
    session_max_age=6 * 3600,             # Task-local cookie freshness (seconds)
    cache_dir=Path("tmp/cache"),          # Robots-cache root, not an account profile
    headless=True,                       # Run browser engines headless
    timeout=30,                          # Per-engine timeout (seconds)
    respect_robots=True,                 # Check robots.txt first
    respect_crawl_delay=False,           # Honor Crawl-delay directives
    classifier_level=None,              # Override tier classifier (1-6)
)
```

| Variable                      | Default | Effect                                   |
|-------------------------------|---------|------------------------------------------|
| `SCRAPE_GOAT_RESPECT_ROBOTS` | `1`     | Set `0` to bypass robots.txt globally     |
| `SCRAPE_GOAT_RESPECT_CRAWL_DELAY` | `0` | Set `1` to honour Crawl-delay globally  |
| `SCRAPE_GOAT_PROXY`          | unset   | Set default proxy URL                    |
| `SCRAPE_GOAT_UA`             | unset   | Set default User-Agent string             |

Explicit constructor values take precedence over environment defaults. Proxy
and User-Agent settings apply to engines; robots.txt is fetched separately
using the target's scheme and host with a 10-second timeout. Crawl-delay sleeps
once before the engine chain; it is not a cross-process rate limiter.

`timeout` is a positive integer in seconds, converted to milliseconds for
browser/service APIs that require them. It is not a whole-request deadline:
browser startup, robots.txt, challenge waits, teardown, and escalation can add
time. Missing browser binaries are reported as `EngineNotAvailableError`.

Standalone session/rung caches and the robots cache use versioned SHA-256 filenames and validate
the stored key when loading. Host/origin keys normalize case but retain
punctuation, ports and schemes. Old punctuation-replaced filenames are ignored,
not migrated or deleted; the first request after this upgrade rebuilds cache
state. This prevents similarly named hosts from sharing cookies or robots rules.
The router no longer reads/writes legacy persistent cookie/rung files; these
remain untouched. Named profiles use a separate Windows DPAPI-protected store.

### CLI flags

```text
uv run scrape-goat scrape URL [--tier N] [--force-fresh]
                        [--max-tier 1|2] [--cache-dir ABSOLUTE_PATH]
                        [--max-requests N] [--max-redirects N] [--max-retries N]
                        [--no-respect-robots] [--no-respect-crawl-delay]
                        [--classifier-level N] [--timeout SECONDS]
                        [--session auto|none|ask|PROFILE] [--session-scope LABEL]
                        [--require-auth]
                        [--json] [--verbose]

uv run scrape-goat version
uv run scrape-goat engines [--json]
```

| Flag                    | Effect                                         |
|-------------------------|------------------------------------------------|
| `--tier N`             | Strict engine ceiling (1-6)                    |
| `--max-tier N`         | Anonymous HTTP engine ceiling; only 1 or 2 |
| `--max-requests N`     | Total HTTP sends in bounded mode (default 2)   |
| `--max-redirects N`    | Total same-origin redirect hops (default 0)    |
| `--max-retries N`      | Additional bounded page attempts (default 0)   |
| `--cache-dir PATH`     | Existing absolute caller-owned cache directory |
| `--force-fresh`        | Skip rung cache and cached-session fast path    |
| `--no-respect-robots`  | Bypass robots.txt gate                         |
| `--no-respect-crawl-delay` | Skip Crawl-delay throttle               |
| `--classifier-level N` | Override classifier with this starting tier     |
| `--timeout SECONDS`     | Per-engine timeout (default 30)                |
| `--json`               | Machine-readable JSON envelope on stdout        |
| `--verbose`             | Debug-level logs to stderr                     |
| `--session MODE`       | Task-only, interactive selection or named account profile |
| `--session-scope LABEL` | Use an exact remembered profile/site binding |
| `--require-auth`       | Return interaction-required rather than an anonymous fallback |

An explicit classifier level bypasses the rung cache. The ladder and cache
both honor the tier ceiling. `--force-fresh` also bypasses cached session state.
`--verbose` works before or after `scrape`.
Named sessions use a dedicated local browser without escalation or tier/proxy
overrides; `--force-fresh` does not erase a deliberately selected profile.

### Bounded anonymous HTTP

Use `--max-tier 1` or `--max-tier 2` with an existing absolute cache directory
and an explicit `--session none`:

```bash
uv run scrape-goat scrape https://example.com --session none \
  --max-tier 2 --cache-dir /absolute/path/to/task-cache --json
```

The cache directory must be an existing ordinary directory owned for this task.
The MCP request worker allocates a child directory under it. Bounded robots
rules live within the request. The bounded path rejects URL userinfo, account
selection, required authentication, and a starting/classifier tier above the
ceiling before profile or fetch work. It disables configured proxies and ignores
the default user-agent override for this request. Higher browser and Byparr
engines are deferred, including cached-rung candidates. A classifier result
outside the ceiling returns a typed non-success; it does not silently raise the
ceiling or select a different starting tier.

Bounded mode uses a direct HTTP/1.1 transport with one send per connection.
Tier names still identify logical rungs in results. Each send spends the
shared request budget, including robots.txt and redirect hops. Robots and
crawl-delay policy applies even when legacy bypass options or environment
settings are present. A missing robots.txt with status 404 or 410 permits
fetching. An unresolved robots decision stops the request. Redirects require
an explicit allowance and must stay on the same origin. The direct transport
ignores ambient proxy settings and declines an explicit proxy.

`--classifier-level` selects the starting tier. CLI `--timeout` remains a
per-operation timeout. The Python helper and MCP tool accept the same limits
as snake_case options.

## Reusable Account Sessions

First-time `session login` opens a separate automation browser so the user
can complete login/MFA, with scoped retention consent. Later authorized
instances reuse the enrolled profile; ambiguous/expired/unavailable state
returns interaction-required. Example syntax and platform limits are in
[Account Sessions](docs/SESSION-PROFILES.md).

CLI/MCP JSON now returns an empty `cookies` array and a `cookie_count`,
never raw cookie values. Named-session results provide visible text rather
than the authenticated DOM. This does not make private page content public.

### Content and cleanup

`content_valid` also controls `ok` and the success exit code.
`cleanup_confirmed` describes observed owned-worker teardown. It is `null`
when that surface has no observable worker. Workers are one-shot, so
`worker_reusable` is `false`. When a worker publishes valid content before
teardown fails, the result retains the content and adds `cleanup_diagnostics`.
The router ends the attempt without retrying it or saving its browser state.
An invalid response preserves its fetch error and carries teardown information
separately.

## Exit Codes

| Code | Meaning                               |
|:----:|---------------------------------------|
| 0    | Success (HTTP 2xx + non-empty body)   |
| 1    | Usage error                           |
| 2    | Partial success (ok=False)            |
| 3    | Network / HTTP error                  |
| 4    | Reserved (not currently emitted)       |
| 5    | Bad arguments                         |
| 6    | Session interaction required (selection, scope, login or storage) |

## Error Taxonomy

```python
from scrape_goat import ScrapeResultError, ScrapeRouter

router = ScrapeRouter()
result = router.get("https://example.com")
if isinstance(result, ScrapeResultError):
    print(result.error.url, result.error.tier, result.error.engine)
    for info in result.retry_history:
        print(info.attempt, info.engine, info.error)
elif not result.ok:
    print(result.blocked_reason)  # robots.txt denial
else:
    print(result.html)
```

Engine failures are recorded as structured errors and retry history.
Invalid URLs, out-of-range tiers, and nonpositive timeouts raise `ValueError`
in the Python API. The CLI returns exit 5; MCP returns `ok: false` with an
error payload. Tier 6 requires a real Byparr response and never falls back to
curl under the Byparr name.

## MCP server

After syncing the checkout, configure a stdio client with this command. Replace
the example path with its absolute checkout path:

```bash
uv run --project /path/to/scrape-goat scrape-goat-mcp
```

This runs the local source; it does not require a registry release.

Tools are `scrape`, `engines`, and `version`. The legacy MCP scrape path runs
in a worker thread so browser SDKs do not collide with the MCP event loop.
For an explicitly bounded anonymous request, pass `max_tier` 1 or 2,
`session="none"`, and an existing absolute `cache_dir`. That path owns one
HTTP-only Python child, bounds JSON input/output and diagnostic output, and
uses a whole-request `request_timeout` from greater than 0 through 300 seconds
(default 60). On timeout or cancellation it terminates and drains the owned
child before returning/raising. A complete valid outcome can survive a
subsequent cleanup failure. After a child handle is obtained, the five-second
cleanup budget is separate from the request deadline. A timeout or cancellation
during process creation remains owned until that launch resolves, so a stalled
launch can delay the response and a late child can be terminated and reaped.
Child state and partial evidence are retained under the caller-owned cache
directory.

Omitting `max_tier` preserves the legacy thread-based behavior and its existing
cancellation limits. `request_timeout` without `max_tier` is rejected. Neither
path claims arbitrary descendant-process containment. `engines` is an offline
import inventory, not a health probe. HTTP/SSE hosting requires a separately
managed bridge; the package server itself supports stdio only.
Concurrent SeleniumBase calls serialize driver construction and its stdout
redirection so startup diagnostics cannot overlap save/restore operations.
Navigation runs outside that lock; this is not a process-wide logging lock.

## Optional agent adapters

Some development workspaces include client-specific adapter examples. These
are optional workspace material, not required public-package files or a
guarantee of compatibility with a particular client. The library, CLI, and MCP
server work without them. Use the source-checkout MCP command above and adapt
the launch configuration to the client's documented schema. The CLI contract
is implemented in [`cli.py`](src/scrape_goat/cli.py).

## Architecture

```text
User code / CLI
      |
      v
 ScrapeRouter.get(url)
      |
      +-- robots.txt gate (RobotsCache, 6h TTL)
      |
      +-- TierClassifier.predict(url, context)  --> starting tier
      |
      +-- [rung cache hit?]  --> call winning engine directly
      |
      +-- [cached session?]  --> try curl_cffi with cookies
      |
      +-- Escalation ladder (Tier 1-6)
              |
              v
         ScrapeResult  (html, status_code, source, parsed, retry_history)
         or ScrapeResultError (ok=False, error, retry_history)
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for local development and how to share
a report. From a prepared checkout:

```bash
uv run pytest
uv run quality-gate/scripts/run-eval.py
uv run quality-gate/scripts/run-eval.py --fast
```

The full gate runs lint, type checking, structure, coverage, and security
checks; `--fast` runs only lint, type checking, and structure. See the
[quality-gate guide](quality-gate/README.md) for thresholds and limitations.
Local tests do not establish live browser, service, or registry readiness.

## Acknowledgements

| Engine        | Library / Project                | License | Role                         |
|---------------|----------------------------------|---------|------------------------------|
| Tier 1-2      | [curl_cffi](https://github.com/yifeikong/curl_cffi) | MIT | TLS fingerprint impersonation |
| Tier 3        | [Scrapling](https://github.com/D4Vinci/Scrapling) | BSD-3 | Async browser + CF Turnstile |
| Tier 4        | [SeleniumBase](https://github.com/seleniumbase/SeleniumBase) | MIT | Undetected Chrome mode |
| Tier 5        | [CloakBrowser](https://github.com/CloakHQ/CloakBrowser) | MIT | Anti-detect Chromium |
| Tier 6        | [ThePhaseless/Byparr](https://github.com/ThePhaseless/Byparr) | GPL-3.0 | External sidecar with a FlareSolverr-compatible API |
| robots.txt    | [Protego](https://github.com/woidentech/protego) | BSD-3 | RFC 9309 parsing             |

Byparr's container metadata declares GPL-3.0. Its license is separate from
scrape-goat's MIT license; consult the upstream project's license when using
or distributing the sidecar.

## See also

- [CHANGELOG.md](CHANGELOG.md) — pre-release source history.
- [CONTRIBUTING.md](CONTRIBUTING.md) — local development and contribution guidance.
- [SECURITY.md](SECURITY.md) — vulnerability reporting policy.
- [FUNDING.md](FUNDING.md) — current funding status.
- [SUPPORT.md](SUPPORT.md) — where to ask for help.

## License

[MIT](LICENSE) — see LICENSE for the full text.
