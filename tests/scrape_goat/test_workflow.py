"""Deterministic acceptance and switching tests; no external requests."""

import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from scrape_goat.workflow import (
    RETEST_NOTE,
    FetchPage,
    FetchWorkflow,
    HTTPXProvider,
    PlaywrightProvider,
    RequestsProvider,
    web_workflow,
)

URL = "https://ordinary.test/"
GOOD = FetchPage("<html><body><p>Useful content</p></body></html>", 200, URL)


def provider(name, outcome, calls):
    def fetch(url, **options):
        calls.append(name)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return SimpleNamespace(name=name, fetch=fetch)


@pytest.mark.parametrize(
    "failed",
    [
        TimeoutError(),
        FileNotFoundError(),
        ImportError(),
        FetchPage("", 200, URL),
        FetchPage("<script>Useful content</script><body>Shell</body>", 200, URL),
        FetchPage("temporary unavailable", 503, URL),
        FetchPage('{"incomplete":', 200, URL, "application/json"),
    ],
)
def test_switches_to_working_replacement_once(failed):
    calls = []
    workflow = FetchWorkflow(
        [
            provider("first", failed, calls),
            provider("replacement", GOOD, calls),
        ]
    )
    result = workflow.fetch(URL, expected_text="Useful content")
    assert result.ok and result.provider == "replacement"
    assert calls == result.attempted == ["first", "replacement"]
    assert result.retest_later[0].recommendation == RETEST_NOTE


@pytest.mark.parametrize("status", [400, 401, 403, 404, 405, 410, 429, 451])
def test_denial_rate_limit_and_missing_page_do_not_trigger_bypass(status):
    calls = []
    result = FetchWorkflow(
        [
            provider("denied", FetchPage("denied", status, URL), calls),
            provider("must-not-run", GOOD, calls),
        ]
    ).fetch(URL)
    assert not result.ok and result.terminal
    assert calls == ["denied"]


@pytest.mark.parametrize(
    "body",
    [
        "<title>Just a moment...</title><body>Useful content</body>",
        "<title>Verify you are human</title>",
        "<script>window._cf_chl_opt = {};</script><body>Useful content</body>",
    ],
)
def test_challenge_does_not_trigger_bypass(body):
    calls = []
    result = FetchWorkflow(
        [
            provider("challenge", FetchPage(body, 200, URL), calls),
            provider("must-not-run", GOOD, calls),
        ]
    ).fetch(URL)
    assert not result.ok and result.terminal and calls == ["challenge"]


def test_documentation_mention_is_not_challenge():
    page = FetchPage(
        "<title>Guide</title><body>Just a moment... is a challenge title</body>", 200, URL
    )
    result = FetchWorkflow([provider("docs", page, [])]).fetch(URL, expected_text="challenge title")
    assert result.ok


def test_deferred_provider_is_removed_from_active_setup():
    calls = []
    workflow = FetchWorkflow(
        [
            provider("bad", GOOD, calls),
            provider("good", GOOD, calls),
        ],
        deferred={"bad": "real run did not pass"},
    )
    assert workflow.active_plan() == ["good"]
    result = workflow.fetch(URL)
    assert result.ok and calls == ["good"]
    assert result.retest_later[0].provider == "bad"


def test_all_failures_are_explicit_not_false_success():
    calls = []
    result = FetchWorkflow([provider("empty", FetchPage("", 200, URL), calls)]).fetch(URL)
    assert not result.ok and result.provider is None
    assert result.retest_later and result.reason


@pytest.mark.parametrize(
    "url",
    [
        "file:///secret",
        "/relative",
        "https://name:synthetic@ordinary.test/",
        "https://:443/",
        "https://ordinary.test:invalid/",
    ],
)
def test_invalid_url_rejected_before_provider_call(url):
    calls = []
    with pytest.raises(ValueError):
        FetchWorkflow([provider("unused", GOOD, calls)]).fetch(url)
    assert not calls


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True])
def test_invalid_timeout_rejected(timeout):
    with pytest.raises(ValueError):
        FetchWorkflow([]).fetch(URL, timeout=timeout)


def test_duplicate_and_unknown_deferred_provider_rejected():
    entry = provider("one", GOOD, [])
    with pytest.raises(ValueError):
        FetchWorkflow([entry, entry])
    with pytest.raises(ValueError):
        FetchWorkflow([entry], deferred={"unknown": "reason"})


def test_required_selector_and_json_acceptance():
    result = FetchWorkflow([provider("html", GOOD, [])]).fetch(URL, selector="p")
    assert result.ok
    missing = FetchWorkflow([provider("html", GOOD, [])]).fetch(URL, selector=".missing")
    assert not missing.ok
    data = FetchPage(json.dumps({"answer": 42}), 200, URL, "application/json")
    assert FetchWorkflow([provider("json", data, [])]).fetch(URL, expected_text="42").ok
    assert not FetchWorkflow([provider("json", data, [])]).fetch(URL, selector="p").ok


def test_adapter_names_are_explicit():
    assert HTTPXProvider().name == "httpx"
    assert RequestsProvider().name == "requests"
    assert PlaywrightProvider(channel="msedge").name == "playwright-msedge"


def test_playwright_provider_passes_channel_as_a_typed_keyword(monkeypatch):
    launch_calls = []
    close_calls = []
    response = SimpleNamespace(status=200, headers={"content-type": "text/html"})

    class FakePage:
        url = URL

        def goto(self, url, *, wait_until, timeout):
            assert (url, wait_until, timeout) == (URL, "domcontentloaded", 1000)
            return response

        def content(self):
            return GOOD.body

        def locator(self, selector):
            assert selector == "body"
            return SimpleNamespace(inner_text=lambda *, timeout: "Useful content")

    class FakeContext:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return False

        def new_page(self):
            return FakePage()

    class FakeBrowser:
        def new_context(self):
            return FakeContext()

        def close(self):
            close_calls.append(True)

    def launch(**kwargs):
        launch_calls.append(kwargs)
        return FakeBrowser()

    class FakePlaywrightRuntime:
        def __enter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))

        def __exit__(self, exc_type, exc_value, traceback):
            return False

    playwright = ModuleType("playwright")
    playwright.__path__ = []
    sync_api = ModuleType("playwright.sync_api")
    sync_api.sync_playwright = FakePlaywrightRuntime
    playwright.sync_api = sync_api
    monkeypatch.setitem(sys.modules, "playwright", playwright)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    from scrape_goat import workflow
    from scrape_goat._browser_worker import BrowserOutcome

    monkeypatch.setattr(
        workflow,
        "run_browser",
        lambda _, options, _timeout: BrowserOutcome(
            {"result": workflow._fetch_playwright_page(**options)}, True
        ),
    )

    results = [
        PlaywrightProvider().fetch(URL, timeout=1, selector=None),
        PlaywrightProvider(channel="msedge").fetch(URL, timeout=1, selector=None),
    ]

    assert launch_calls == [
        {"headless": True},
        {"headless": True, "channel": "msedge"},
    ]
    assert all(result.body == GOOD.body for result in results)
    assert all(result.status == 200 and result.url == URL for result in results)
    assert all(result.content_type == "text/html" for result in results)
    assert all(result.visible_text == "Useful content" for result in results)
    assert close_calls == [True, True]


def test_default_profile_excludes_failed_browser_channel():
    workflow = web_workflow()
    assert workflow.active_plan() == ["httpx", "requests", "playwright-chromium"]
    assert "playwright-msedge" not in workflow.active_plan()
