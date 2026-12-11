# Validated Page Fetch Workflow

Reviewed: 2026-10-10 (Asia/Hong_Kong).
Scope: explicitly permitted public-page reading, not arbitrary challenge
bypass, authenticated/private scraping, distributed crawling or deployment.

## Active And Deferred Methods

The opt-in `scrape_goat.workflow.web_workflow()` profile uses HTTPX, Requests,
then Playwright's bundled Chromium for required rendered content.
Each provider is called at most once per fetch. Failures are in `retest_later`
with **Test again if necessary in the future**. Explicit `deferred` providers
are excluded from setup before fetching. A missing JavaScript selector does
not globally blacklist an HTTP client that works for plain pages.

**Deferred from this profile:** `playwright-msedge`. It failed three real browser
cases in the first serial09 matrix. The adapter is retained for future explicit
retesting, not in the active default. Bundled Chromium replaced it and passed
controlled/public rendering cases. No installation was needed.

The original six scrape-goat engines have not all failed real tests. They are
not deleted/retired by a classifier bug. `ScrapeRouter` accepts
`deferred_engines={name: reason}`, excludes them even from cached winners, and
reports retest notes through `engine_plan()`. Failed engines are not called
twice in one request. The classifier never recommends a failed tier; it raises
`NoAvailableTierError` if no compatible unfailed tier remains. Tor tier6 is not
silently replaced by plain HTTP. Per-request failures do not auto-persist a
global ban; configured deferrals persist for that router instance.

Existing MCP registration/engine registry are unchanged. This is an opt-in
library workflow, not an installed-service switch. Use only permitted URLs and
honor robots/rate limits. The new workflow is not a robots crawler/login flow.

## Use

```python
from scrape_goat.workflow import web_workflow

result = web_workflow().fetch(
    "https://quotes.toscrape.com/js/",
    selector=".quote .text",
    expected_text="Albert Einstein",
    timeout=15,
)
if result.ok:
    html = result.page.body
else:
    failures_to_retest = result.retest_later
```

Expected text is checked against visible text, not script/style data. The
selector must exist; Playwright also waits for a visible first match. JSON is
parsed. HTTP200/importable package alone is not success.

Authentication/access denials, rate limits, ordinary client errors and detected
challenge pages terminate without bypass/repeated calls. Empty pages, invalid
JSON, missing content and bounded technical failures permit the next provider.
No proxy rotation/CAPTCHA solving/stored browser profile/paid API/login
credentials. TLS verification stays enabled.

HTTP timeouts are inactivity/connect/read bounds, not an absolute whole-download
deadline. HTTP redirects are capped at5. Browser navigation/selector waits are
bounded. Untrusted unbounded streams/server-side user-supplied URLs need further
containment. This profile does not promise arbitrary-site access.

## Evidence

External evidence:
`C:\Users\Joey Chiu\AppData\Local\Temp\codex-goat-validation-20261010-serial09`.
Programme PLAN `PA25-SCRAPE-SERIAL09-20261010`.
Initial policy/router red10fail/107pass/raw1; first green151pass/raw0.
Exhaustive64 failed-tier subsets across4 URL types expanded to407pass/raw0
before final default-profile test; the next run408pass/raw0.
Coordinator review found loss of final error details when the only remaining
engine had already failed through a cached attempt. Two added regressions
failed against that revision (2fail/408pass/raw1); the fix preserves the
cached error/tier without repeating the engine. Final410pass/raw0, no xfails.
Scoped final Ruff lint/format and three-source mypy/imports-skipped raw0.
Actual command/XML/receipt owns counts.
Initial lint failures/no-change patch failure retained.
Initial closure reporter raw1 (raw versus canonical scope-digest comparison)
is retained; unchanged native scopes/baselines pass their finite checks.
Actual closing receipt: `final-receipt-02.json`.

First live matrix36/39/raw1: Edge failed controlled JS and both public JS
pages, bundled Chromium passed its probe. Changed active channel39/39/raw0.
Final matrix adds redirect loop/exact default profile on delayed public JS:
41/41/raw0 (23 controlled live,18 public live), in
`live-matrix-final-results.json`. Observed installed versions: HTTPX0.28.1,
Requests2.34.2, Playwright1.59.0; these are tested versions, not latest claims.
Correct denial/error rejection is a passing handling check, not successful
page retrieval.

Controlled real sockets: HTML/JSON, redirects/gzip/synthetic cookies,
401/403/404/429/451, empty/invalid JSON/503/challenge/timeout/redirect loop,
delayed JavaScript. Public: example.com HTML; httpbingo JSON/redirect/gzip/
Unicode/403/404/429; Quotes to Scrape ordinary/immediate/delayed JS.
17 public cases in the39-case run; final default-profile check adds one.
No external denial bypass, real credential/cookie read/logging. Temporary
controlled servers/threads and browser contexts are closed.

## Alternatives

Survey narrowed to replacement projects/documentation per user request.
No scholarly PDFs acquired/clone/install/private business brief read.
Live J03/browser-goat and J21/scrape-goat remain separate; held R14 untouched.
Local web-scraping reference names included Scrapling. No clone decision,
star/license/maintenance score or popularity-based readiness claim.

| Rank | Option | Impact/Cost/Fit/Risk | Decision |
|------|--------|---------------------|----------|
| 1 | HTTPX | High/small installed adapter/high/low | Adopted; actual public/controlled checks |
| 2 | Playwright Chromium | High/existing browser/high/moderate | Adopted after actual rendered-content checks |
| 3 | Requests | Medium/small installed adapter/high/low | Independent HTTP fallback, actual runs |
| 4 | Existing curl_cffi | High/already integrated/high/moderate | Retained, classifier bug does not retire it |
| 5 | Crawlee | High/new dependency and storage lifecycle/moderate/moderate | Future crawl candidate, not installed/tested |
| 6 | Scrapy | High/larger crawl framework/moderate/moderate | Future multi-page candidate, not needed here |
| 7 | Existing Scrapling | Medium/existing browser boundary/moderate/moderate | Retained, no new real engine acceptance |
| 8 | Existing SeleniumBase | Medium/driver runtime/moderate/higher | Retained, not promoted here |
| 9 | Existing CloakBrowser/Byparr | Specialized/custom runtime-service/narrow/higher | Retained, no bypass/service experiment |
| 10 | Tenacity | Retry mechanics/additional policy/low/moderate | Not a fetch replacement; not added |
| Deferred | Playwright Edge | Rendering/existing optional channel/observed failure | Retest later, excluded from default |

Decision: CONCLUDE for finite ordinary/rendered profile; DEEPEN only when a new
concrete permitted workload fails. No infinite switching, universal reliability,
or automatic reactivation. Do not repeat identical failed runs without changed
input or explicit retest authorization.

Primary docs reviewed in-session:
- HTTPX: `https://www.python-httpx.org/advanced/timeouts/`,
  `https://www.python-httpx.org/advanced/transports/`.
- Playwright: `https://playwright.dev/python/docs/intro`.
- Requests: `https://requests.readthedocs.io/en/latest/user/quickstart/`.
- Crawlee: `https://crawlee.dev/python/docs/guides/error-handling`.
- Scrapy: `https://docs.scrapy.org/en/latest/topics/spider-middleware.html`.
- curl_cffi: `https://curl-cffi.readthedocs.io/en/latest/`.
- Tenacity: `https://tenacity.readthedocs.io/en/latest/`.
- Public test sites: `https://httpbingo.org/`,
  `https://quotes.toscrape.com/`, `https://quotes.toscrape.com/js/`.

## Revalidate

```powershell
uv run --offline --no-sync --no-env-file python -I -B scripts/validate_fetch_workflow.py --online --output <new-external-evidence-file.json>
```

Prepared environment/no installs. Runner loads only workflow, bypassing the
package initializer. Without `--online` only temporary local fixtures run.
Evidence is never overwritten. Use low volume and a changed scenario/revision
or explicit request. Future Edge retest is opt-in `--browser-channel msedge`,
not active default/automation.

Focused checks are not full five gates/suite/registered MCP/original six-engine
acceptance/production deployment. Finite file evidence preserves declared
bytes/sentinels, not Git attribution or whole-workspace cleanliness.
