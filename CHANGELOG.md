# Changelog

This file records source changes. The package metadata currently uses `0.1.0`,
but the project is in pre-release source development; no published release is
recorded here. Dated source milestones are development history, not release
dates or evidence of registry availability.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Fixed
- Allow a bounded Byparr response grace period for browser startup.
- Run MCP scraping off the server event loop so Scrapling and synchronous
  browser SDKs can initialize without nested-event-loop errors.
- Honor programmatic tier overrides, keep explicit starting tiers ahead of
  cached winners, try tier 1 on a cold cache, and preserve cache-hit retry history.
- Preserve curl cookies and browser user agents; accept string cache paths;
  ignore malformed persisted cache data instead of crashing.
- Convert Scrapling timeouts from seconds to milliseconds and pass proxy/cookie
  settings through. Honor SeleniumBase timeout/headless/proxy settings and use
  actual navigation statuses instead of inventing HTTP 200 responses.
- Reject empty bodies, failed HTTP responses, and remaining challenge pages
  before the router records success or updates caches.
- Remove the hidden curl fallback from Byparr. Tier 6 now reports actual service
  failure and sends the configured timeout and proxy to the service.
- Fetch robots.txt from the requested origin, call the supported Protego
  crawl-delay API, and keep crawl-delay opt-in for both CLI and MCP.
- Validate input before network access, honor documented environment defaults,
  accept trailing `--verbose`, and resolve relative URLs in the BS4 parser.
- Keep SeleniumBase startup diagnostics off CLI/MCP stdout.
- Make formatting/security gates fail closed on nonzero exits; add Bandit to
  dev dependencies and enable it by default. Report skipped gates accurately.
- Remove broad mypy error suppression and type the engine registry/results,
  classifier signals, CLI data, parser boundaries, and MCP annotations.
- Prevent host-name collisions in session, rung and robots cache filenames with
  versioned SHA-256 keys and stored-key validation. Ignore ambiguous legacy
  records rather than reusing another host's cookies or robots rules.
- Serialize SeleniumBase driver startup and stdout redirection across worker
  threads; restore stdout even when startup raises.

### Changed
- SeleniumBase and CloakBrowser are now genuinely optional `browser` extras.
  BeautifulSoup is a direct dependency for the supported parser fallback.
- Engine inventories distinguish Python importability from untested runtime
  readiness. Installation docs no longer advertise nonexistent Docker artifacts.
- Normalize pre-existing Ruff formatting drift uncovered by the repaired gate.
- Make public documentation source-checkout-first, remove unconfirmed repository
  URLs from package metadata, and remove release and support-service claims.
- Correct Byparr attribution to the external GPL-3.0 sidecar from
  [ThePhaseless/Byparr](https://github.com/ThePhaseless/Byparr). The project's own
  MIT license is unchanged.

### Added
- Deterministic regression and contract tests covering local HTTP, browser
  adapters, MCP event-loop execution, cache failures, option handling and gates.
- Actual stdio MCP initialize/list-tools/tool-call regression using a local
  fixture, including success, robots denial and malformed input.

## 0.1.0 source milestone (unpublished) - 2026-09-10

These entries describe the initial source milestone. Later corrections are
listed above; this section is not a statement of current test results or
publication readiness.

### Added
- **Multi-engine orchestrator** with 6-tier progressive escalation:
  Tier 1 `curl_cffi_cached`, Tier 2 `curl_cffi_fresh`, Tier 3 `scrapling`,
  Tier 4 `seleniumbase`, Tier 5 `cloakbrowser`, Tier 6 `byparr`.
  Public API: `ScrapeRouter.get(url)`.
- **Import guards** for optional engine dependencies, with unavailable engines
  reported in `retry_history`.
- **Per-domain session cache** (`session.py`) with Cloudflare clearance cookie
  persistence for subsequent requests.
- **Rung cache** (`session.RungCache`) — caches the winning engine per domain
  for 24 hours so subsequent calls skip the full ladder.
- **Robots.txt gate** (`session.RobotsCache`) — RFC 9309-compliant Protego
  parser with 6-hour TTL, fail-open semantics, and optional Crawl-delay.
- **Tier classifier** (`classifier.TierClassifier`) — rule-based
  predictor that picks a starting tier (1–6) from URL + context before the
  engine ladder runs.
- **Scrapling parser delegation** (`parsers.parse`) — Scrapling `Adaptor`
  for `title`, `meta_description`, `links`, `images`, `text` with
  BeautifulSoup fallback. Router exposes `ScrapeResult.parsed`.
- **Structured error taxonomy** (`errors.py`) — `ScrapeError` base plus
  `NetworkError`, `ProxyError`, `HttpError`, `RateLimitError`, `BlockedError`,
  `JsRequiredError`, `EngineNotAvailableError`. `ScrapeResultError` for
  returned engine failures and `RetryInfo` per attempt. Invalid caller input
  can still raise an exception.
- **CLI** (`cli.py`) — stdlib argparse exposing `scrape`, `engines`, `version`
  subcommands. See the [README](README.md#exit-codes) for exit-code meanings and
  the reserved code.
- **Console scripts** — `scrape-goat` and `scrape-goat-mcp` registered in
  `pyproject.toml [project.scripts]`.
- **MCP server** (`mcp_server.py`) — FastMCP over stdio with three tools:
  `scrape`, `engines`, and `version`.
- **Optional adapter examples** for development workspaces. These are not
  required public-package files or evidence of client compatibility.
- **Quality gate harness** (`quality-gate/scripts/run-eval.py`) — five gates:
  `lint` (ruff), `typecheck` (mypy), `structure`, `coverage` (pytest ≥ 50%),
  `security` (bandit). See the [quality-gate guide](quality-gate/README.md) for
  current thresholds; this entry does not certify a current gate run.
- **`server.json`** — draft MCP registry metadata, not a published listing or
  a registry-ready package descriptor.
- **Documentation** — README, contribution and support guides, this changelog,
  and the project MIT license.

### Fixed (during source hardening)
- FIX-1: README no longer claims `pip install scrape-goat` works (pre-publish).
- FIX-4: Quality gate subprocess switched from `uv run pytest` to direct
  venv Python to bypass the Windows uv-trampoline bug.
- FIX-5: `test_timeout` switched to non-routable TEST-NET-1 (`192.0.2.1`).
- FIX-6: `test_parsers.py` moved from `src/` to `tests/`.
- FIX-7: Quality-gate documentation reference corrected to
  `quality-gate/scripts/run-eval.py`.
- FIX-8: Added `[project.scripts]` (`scrape-goat`, `scrape-goat-mcp`).
- FIX-9: Added package metadata, including license, classifiers, and keywords.
  Unconfirmed repository URLs were later removed; see Unreleased above.
- FIX-11: Widened `uv_build` pin to `>=0.5.0,<1.0.0`.
- MOD-3: Removed an embedded smoke-test block from `router.py`.
- MOD-6: Expanded `.gitignore` to full Python + IDE + dev-config patterns.
- MCP-1: Added `mcp_server.py` (FastMCP, three tools, stdio transport).
- MCP-2: Added tests for `mcp_server.py`.
- MCP-3: `except ScrapeError` (removed the dataclass `ScrapeResultError`
  from an `except` clause that would have raised `TypeError`).

### Limitations recorded at the source milestone
- Browser tiers (SeleniumBase UC, CloakBrowser, Byparr) need a real browser
  binary and (for Byparr) a separately deployed service. Local fixture tests
  do not establish live engine readiness.
- HTTP/SSE transport for the MCP server is intentionally out of scope for
  this milestone; only stdio is implemented.
- `engines.py`, `classifier.py`, `errors.py`, and `cli.py` are each above
  the 300-line guideline at the milestone. A future split has no committed
  release date.
- Public repository creation and package publication remain subject to owner
  approval. No live repository or registry listing should be inferred from
  local metadata or workflow files.
