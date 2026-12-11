"""Synthetic account state only; no real login, profile, or browser is opened."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

import scrape_goat.profile_browser as browser_module
import scrape_goat.router as router_module
from scrape_goat.profile_browser import fetch_profile, login_profile
from scrape_goat.profiles import (
    ProfileStore,
    SessionInteractionRequired,
    new_profile,
    profile_name,
    session_origin,
    validate_state,
)
from scrape_goat.router import ScrapeRouter
from scrape_goat.session import RungCache, SessionCache
from scrape_goat.state_protection import ProtectionUnavailable, WindowsStateProtector

URL = "https://portal.example/reports"
ORIGIN = "https://portal.example"
SECRET = "synthetic-session-secret"
STATE = {
    "cookies": [{"name": "session", "value": SECRET, "domain": "portal.example", "path": "/"}],
    "origins": [{"origin": ORIGIN, "localStorage": [{"name": "token", "value": SECRET}]}],
}


class FixtureProtector:
    """Reversible fixture, never used by production defaults."""

    def seal(self, data):
        return b"fixture:" + data[::-1]

    def open(self, data):
        if not data.startswith(b"fixture:"):
            raise ProtectionUnavailable("invalid fixture envelope")
        return data[8:][::-1]


@pytest.fixture
def store(tmp_path):
    return ProfileStore(tmp_path / "profiles", protector=FixtureProtector())


def enroll(store, name="work", account="work-account", state=None):
    with store.lease(name, URL, allow_create=True) as lease:
        profile = new_profile(name, account, (ORIGIN,), state or STATE, URL)
        lease.commit(profile)
    return profile


@pytest.mark.parametrize("name", ["../work", "Work", "", "none", "auto", "ask", "registry", "a/b"])
def test_aliases_are_not_paths_or_reserved_names(name):
    with pytest.raises(ValueError):
        profile_name(name)


@pytest.mark.parametrize(
    "url", ["http://portal.example", "https://u:p@portal.example", "file:///x", "bad"]
)
def test_account_scope_rejects_unsafe_origins(url):
    with pytest.raises(ValueError):
        session_origin(url)


def test_origin_uses_exact_scheme_host_port():
    assert session_origin("https://PORTAL.example:443/a") == ORIGIN
    assert session_origin("https://portal.example:8443/a") != ORIGIN
    assert session_origin("http://127.0.0.1:8123/a") == "http://127.0.0.1:8123"


def test_anonymous_resolution_does_not_create_or_read_store(store, monkeypatch):
    monkeypatch.setattr(store, "_read", lambda *a, **k: pytest.fail("unexpected store read"))
    assert store.resolve(URL) is None
    assert store.resolve(URL, "none") is None
    assert not store.root.exists()


@pytest.mark.parametrize(
    "mode,reason", [("ask", "selection_required"), ("none", "authentication_required")]
)
def test_required_interaction_does_not_create_store(store, mode, reason):
    with pytest.raises(SessionInteractionRequired) as exc:
        store.resolve(URL, mode, require_auth=True)
    assert exc.value.reason == reason
    assert not store.root.exists()


def test_protected_roundtrip_is_reusable_without_consent_prompt(store):
    profile = enroll(store)
    raw = (store.root / "work.sgp").read_bytes()
    assert SECRET.encode() not in raw
    assert not raw.startswith(b"{")
    second = ProfileStore(store.root, protector=FixtureProtector())
    with second.lease("work", URL) as lease:
        assert lease.profile.state == profile.state
        assert lease.profile.account == "work-account"
    assert not list(store.root.glob("*.lock"))


def test_missing_scope_does_not_fall_back_to_other_account(store):
    enroll(store)
    with pytest.raises(SessionInteractionRequired) as exc:
        with store.lease("personal", URL):
            pytest.fail("unexpected lease")
    assert exc.value.reason == "profile_missing"
    with pytest.raises(SessionInteractionRequired) as exc:
        with store.lease("work", "https://other.example"):
            pytest.fail("unexpected lease")
    assert exc.value.reason == "scope_mismatch"


def test_binding_is_exact_and_ambiguity_is_not_last_writer_wins(store):
    enroll(store)
    store.bind("work", URL, "client-a")
    assert store.resolve(URL, scope="client-a") == "work"
    assert store.resolve(URL, scope="client-b") is None
    assert store.resolve("https://other.example", scope="client-a") is None
    enroll(store, "personal", "personal-account")
    store.bind("personal", URL, "client-a")
    with pytest.raises(SessionInteractionRequired) as exc:
        store.resolve(URL, scope="client-a")
    assert exc.value.reason == "ambiguous_profile"
    assert store.resolve(URL, "work", scope="client-a") == "work"


def test_auth_required_without_binding_is_not_anonymous(store):
    with pytest.raises(SessionInteractionRequired) as exc:
        store.resolve(URL, require_auth=True)
    assert exc.value.reason == "selection_required"


def test_one_profile_writer_and_lease_release(store):
    enroll(store)
    with store.lease("work", URL):
        with pytest.raises(SessionInteractionRequired) as exc:
            with store.lease("work", URL):
                pass
        assert exc.value.reason == "profile_busy"
    with store.lease("work", URL) as lease:
        assert lease.profile.name == "work"
    with pytest.raises(RuntimeError, match="not active"):
        lease.commit(lease.profile)


def test_profile_account_cannot_silently_change(store):
    profile = enroll(store)
    original = (store.root / "work.sgp").read_bytes()
    with store.lease("work", URL) as lease:
        with pytest.raises(SessionInteractionRequired, match="different account"):
            lease.commit(replace(profile, account="other-account"))
    assert (store.root / "work.sgp").read_bytes() == original


@pytest.mark.parametrize(
    "state",
    [
        [],
        {"cookies": "wrong"},
        {"cookies": [{"name": "a", "value": "b", "domain": "other.example"}]},
        {"cookies": [], "origins": [{"origin": "https://other.example"}]},
    ],
)
def test_reject_cross_origin_or_malformed_state(state):
    with pytest.raises(ValueError):
        validate_state(state, (ORIGIN,))


def test_corrupt_store_fails_closed_without_plaintext_fallback(store):
    enroll(store)
    (store.root / "work.sgp").write_bytes(b'{"state":"not protected"}')
    with pytest.raises(SessionInteractionRequired) as exc:
        with store.lease("work", URL):
            pass
    assert exc.value.reason == "protected_storage_unavailable"


def test_unavailable_protection_precedes_directory_creation(tmp_path):
    class Unavailable(FixtureProtector):
        def seal(self, data):
            raise ProtectionUnavailable("offline")

    store = ProfileStore(tmp_path / "absent", protector=Unavailable())
    with pytest.raises(SessionInteractionRequired) as exc:
        enroll(store)
    assert exc.value.reason == "protected_storage_unavailable"
    assert not store.root.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI backend")
def test_real_dpapi_roundtrip_for_synthetic_secret():
    protector = WindowsStateProtector()
    sealed = protector.seal(SECRET.encode())
    assert SECRET.encode() not in sealed
    assert protector.open(sealed) == SECRET.encode()
    with pytest.raises(ProtectionUnavailable):
        protector.open(b"not-dpapi")


def test_atomic_failure_preserves_previous_profile(store, monkeypatch):
    profile = enroll(store)
    original = (store.root / "work.sgp").read_bytes()
    monkeypatch.setattr(os, "replace", lambda *args: (_ for _ in ()).throw(OSError("fixture")))
    with store.lease("work", URL) as lease:
        with pytest.raises(SessionInteractionRequired):
            lease.commit(replace(profile, updated_at=profile.updated_at + 1))
    assert (store.root / "work.sgp").read_bytes() == original
    assert not list(store.root.glob(".session-*"))


def test_directory_permission_failure_is_structured(store, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError("synthetic filesystem detail must not leak")

    monkeypatch.setattr(Path, "mkdir", denied)
    with pytest.raises(SessionInteractionRequired) as exc:
        enroll(store)
    assert exc.value.reason == "protected_storage_unavailable"
    assert "filesystem detail" not in json.dumps(exc.value.as_dict())


def test_lease_cleanup_failure_is_not_reported_as_clean_stop(store, monkeypatch):
    enroll(store)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rmdir", lambda *a: (_ for _ in ()).throw(OSError("fixture")))
        with pytest.raises(SessionInteractionRequired) as exc:
            with store.lease("work", URL):
                pass
    assert exc.value.reason == "profile_busy"
    assert (store.root / ".work.lock").exists()
    # Fixture-owned explicit recovery, not production stale-lock cleanup.
    (store.root / ".work.lock").rmdir()


class FakePage:
    url = URL

    def __init__(self, status=200, final_url=URL, fail_selector=False):
        self.status = status
        self.final_url = final_url
        self.fail_selector = fail_selector
        self.visits = []

    def goto(self, url, **kwargs):
        self.visits.append(url)
        self.url = self.final_url
        return SimpleNamespace(status=self.status)

    def locator(self, selector):
        return self

    @property
    def first(self):
        return self

    def wait_for(self, **kwargs):
        if self.fail_selector:
            raise RuntimeError("SDK payload must not leak")

    def inner_text(self):
        return f"Invoice 42; {SECRET}"

    def title(self):
        return "Invoices"


def fake_context(monkeypatch, page=None):
    page = page or FakePage()
    calls = []

    @contextmanager
    def context(origins, state, **kwargs):
        calls.append((origins, state, kwargs))
        yield SimpleNamespace(new_page=lambda: page, storage_state=lambda **kw: STATE)

    monkeypatch.setattr(browser_module, "_browser_context", context)

    def fake_worker(_engine, options, _timeout):
        from scrape_goat._browser_worker import BrowserOutcome

        try:
            payload = {"result": browser_module._fetch_profile_page(**options)}
        except SessionInteractionRequired as exc:
            payload = {"error": {"reason": exc.reason, "message": str(exc)}}
        return BrowserOutcome(payload, True)

    monkeypatch.setattr(browser_module, "run_browser", fake_worker)
    return calls


def test_manual_login_requires_explicit_consent_before_browser(store, monkeypatch):
    monkeypatch.setattr(browser_module, "_browser_context", lambda *a, **k: pytest.fail("browser"))
    with pytest.raises(SessionInteractionRequired) as exc:
        login_profile(store, URL, "work", "account", consent=False, confirm=lambda _: True)
    assert exc.value.reason == "consent_required"
    assert not store.root.exists()


def test_manual_login_and_second_instance_reuse(store, monkeypatch):
    calls = fake_context(monkeypatch)
    login_profile(store, URL, "work", "account", consent=True, confirm=lambda _: True)
    assert calls[0][2]["headless"] is False
    result = fetch_profile(
        ProfileStore(store.root, protector=FixtureProtector()), "work", URL, timeout=5
    )
    assert calls[1][2]["headless"] is True
    assert SECRET not in result.html
    assert "Invoice 42" in result.html and "[redacted]" in result.html
    assert not hasattr(result, "cookies")


def test_cancelled_login_does_not_save_credentials(store, monkeypatch):
    fake_context(monkeypatch)
    with pytest.raises(SessionInteractionRequired) as exc:
        login_profile(store, URL, "work", "account", consent=True, confirm=lambda _: False)
    assert exc.value.reason == "login_cancelled"
    assert not (store.root / "work.sgp").exists()

    @contextmanager
    def cleanup_failure(*args, **kwargs):
        yield SimpleNamespace(new_page=FakePage, storage_state=lambda **kw: STATE)
        raise RuntimeError("synthetic cleanup failure")

    monkeypatch.setattr(browser_module, "_browser_context", cleanup_failure)
    with pytest.raises(SessionInteractionRequired) as exc:
        login_profile(store, URL, "work", "account", consent=True, confirm=lambda _: True)
    assert (store.root / "work.sgp").is_file()
    assert "check profile" in str(exc.value)
    assert "no new state was saved" not in str(exc.value)


@pytest.mark.parametrize(
    "status,final_url,reason",
    [
        (401, URL, "reauthentication_required"),
        (403, URL, "site_refused"),
        (429, URL, "site_refused"),
        (200, "https://other.example", "scope_mismatch"),
        (200, ORIGIN + "/login", "reauthentication_required"),
    ],
)
def test_auth_failures_never_switch_profiles_or_engines(
    store, monkeypatch, status, final_url, reason
):
    enroll(store)
    original = (store.root / "work.sgp").read_bytes()
    fake_context(monkeypatch, FakePage(status, final_url))
    with pytest.raises(SessionInteractionRequired) as exc:
        fetch_profile(store, "work", URL, timeout=1)
    assert exc.value.reason == reason
    assert (store.root / "work.sgp").read_bytes() == original


def test_named_router_uses_only_local_profile_transport(store, tmp_path, monkeypatch):
    enroll(store)
    fake_context(monkeypatch)
    monkeypatch.setattr(
        router_module, "ENGINES", [("byparr", lambda **kw: pytest.fail("escalation"))]
    )
    result = ScrapeRouter(
        session="work",
        profile_store=store,
        cache_dir=tmp_path / "cache",
        proxy=None,
        respect_robots=False,
    ).get(URL)
    assert result.ok and result.source == "session-playwright"
    assert result.cookies == [] and result.session_profile == "work"


@pytest.mark.parametrize("settings", [{"classifier_level": 6}, {"proxy": "http://proxy.invalid"}])
def test_named_router_rejects_incompatible_transport_before_request(store, tmp_path, settings):
    router = ScrapeRouter(
        session="work",
        profile_store=store,
        cache_dir=tmp_path,
        respect_robots=False,
        **settings,
    )
    with pytest.raises(ValueError, match="local Playwright"):
        router.get(URL)


@pytest.mark.parametrize("cache_type", [SessionCache, RungCache])
def test_ephemeral_cache_never_reads_legacy_state(cache_type, tmp_path):
    cache = cache_type(tmp_path / "not-created", persistent=False)
    assert cache.load("portal.example") is None
    if cache_type is SessionCache:
        cache.save("portal.example", STATE["cookies"], "ua")
    else:
        cache.save("portal.example", "scrapling", STATE["cookies"], "ua")
    assert cache.load("portal.example").cookies == STATE["cookies"]
    assert not cache._dir.exists()


def test_default_router_does_not_persist_or_reuse_legacy_cookie_files(tmp_path, monkeypatch):
    monkeypatch.setattr(
        router_module,
        "ENGINES",
        [
            (
                "curl_cffi_cached",
                lambda **kw: {
                    "html": "<html>public</html>",
                    "status_code": 200,
                    "cookies_raw": STATE["cookies"],
                    "user_agent": "ua",
                },
            )
        ],
    )
    router = ScrapeRouter(cache_dir=tmp_path, proxy=None, respect_robots=False)
    assert router.get(URL).ok
    assert router.get(URL).cached
    assert not list(tmp_path.glob("cf_session*")) and not list(tmp_path.glob("rung*"))
    second = ScrapeRouter(cache_dir=tmp_path, proxy=None, respect_robots=False)
    assert second._session_cache.load("portal.example") is None
    assert second._rung_cache.load("portal.example") is None


def test_origin_filter_blocks_unapproved_requests_and_disables_stateful_workers(monkeypatch):
    import playwright.sync_api as api

    routes = []
    sockets = []
    options = []

    class Context:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def set_default_timeout(self, value):
            assert value == 1000

        def route(self, pattern, handler):
            assert pattern == "**/*"
            routes.append(handler)

        def route_web_socket(self, pattern, handler):
            assert pattern == "**/*"
            sockets.append(handler)

    class Browser:
        def new_context(self, **kwargs):
            options.append(kwargs)
            return Context()

        def close(self):
            pass

    @contextmanager
    def runtime():
        yield SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kwargs: Browser()))

    monkeypatch.setattr(api, "sync_playwright", runtime)
    with browser_module._browser_context((ORIGIN,), STATE, headless=True, timeout=1):
        pass
    assert options[0]["service_workers"] == "block"
    assert options[0]["accept_downloads"] is False
    for url, allowed in [(URL, True), ("https://outside.example", False), ("file:///x", False)]:
        calls = []
        routes[0](
            SimpleNamespace(
                request=SimpleNamespace(url=url),
                continue_=lambda: calls.append("continue"),
                abort=calls.append,
            )
        )
        assert calls == (["continue"] if allowed else ["blockedbyclient"])
    for url, allowed in [
        ("wss://portal.example/socket", True),
        ("wss://outside.example/socket", False),
        ("ws://portal.example/socket", False),
    ]:
        calls = []
        sockets[0](
            SimpleNamespace(
                url=url,
                connect_to_server=lambda: calls.append("connect"),
                close=lambda: calls.append("close"),
            )
        )
        assert calls == (["connect"] if allowed else ["close"])


def test_login_renewal_preserves_scoped_consent_and_verification(store, monkeypatch):
    origins = (ORIGIN, "https://identity.example")
    with store.lease("work", URL, allow_create=True) as lease:
        lease.commit(new_profile("work", "account", origins, STATE, URL, "#signed-in"))
    calls = fake_context(monkeypatch)
    login_profile(store, URL, "work", "account", consent=True, confirm=lambda _: True)
    assert calls[0][0] == tuple(sorted(origins))
    with store.lease("work", URL) as lease:
        assert lease.profile.verification_selector == "#signed-in"


def test_browser_failure_payload_is_not_returned(store, monkeypatch):
    enroll(store)

    @contextmanager
    def failure(*args, **kwargs):
        raise RuntimeError(f"sdk url/token {SECRET}")
        yield  # pragma: no cover

    monkeypatch.setattr(browser_module, "_browser_context", failure)
    with pytest.raises(SessionInteractionRequired) as exc:
        fetch_profile(store, "work", URL, timeout=1)
    assert SECRET not in json.dumps(exc.value.as_dict())


@pytest.mark.skipif(
    os.environ.get("SCRAPE_GOAT_PROFILE_LOCAL_BROWSER") != "1" or os.name != "nt",
    reason="Explicit Windows/installed-Chromium synthetic loopback check",
)
def test_real_local_browser_and_dpapi_profile_reuse(tmp_path, local_site):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Existing Chromium binary unavailable; no installation")
    origin = session_origin(local_site)
    with browser_module._browser_context(
        (origin,),
        {"cookies": [], "origins": []},
        headless=True,
        timeout=5,
    ) as context:
        page = context.new_page()
        page.goto(local_site + "/page")
        state = context.storage_state(indexed_db=True)
    store = ProfileStore(tmp_path / "dpapi-profiles")
    with store.lease("fixture", local_site, allow_create=True) as lease:
        lease.commit(new_profile("fixture", "synthetic-fixture", (origin,), state, local_site))
    for _ in range(2):
        result = ScrapeRouter(
            session="fixture",
            profile_store=ProfileStore(store.root),
            cache_dir=tmp_path / "robots",
            proxy=None,
            respect_robots=False,
        ).get(local_site + "/echo-cookie")
        assert result.ok and result.source == "session-playwright"
        assert "fixture=[redacted]" in result.html
        assert result.cookies == []
