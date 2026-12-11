"""Local-only browser transport for an explicitly selected account profile."""

from __future__ import annotations

import html
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

from scrape_goat._browser_worker import run_browser
from scrape_goat._outcome import CleanupDiagnostic, cleanup_failed, publish
from scrape_goat.profiles import (
    ProfileStore,
    SessionInteractionRequired,
    new_profile,
    session_origin,
)


@dataclass
class ProfilePage:
    html: str
    status: int
    profile: str
    cleanup_confirmed: bool | None = None
    cleanup_diagnostic: CleanupDiagnostic | None = None


def _check_launch_url(url: str) -> None:
    session_origin(url)
    parsed = urlsplit(url)
    if parsed.query or parsed.fragment:
        raise ValueError("Manual login URLs must not contain query strings or fragments")


@contextmanager
def _browser_context(
    origins: tuple[str, ...],
    state: dict[str, Any],
    *,
    headless: bool,
    timeout: float,
) -> Any:
    from playwright.sync_api import StorageState, sync_playwright

    def route_request(route: Any) -> None:
        try:
            permitted = session_origin(route.request.url) in origins
        except ValueError:
            permitted = False
        if permitted:
            route.continue_()
        else:
            route.abort("blockedbyclient")

    def route_socket(socket: Any) -> None:
        parts = urlsplit(socket.url)
        scheme = {"wss": "https", "ws": "http"}.get(parts.scheme)
        try:
            permitted = (
                scheme is not None
                and session_origin(urlunsplit((scheme, parts.netloc, "", "", ""))) in origins
            )
        except ValueError:
            permitted = False
        if permitted:
            socket.connect_to_server()
        else:
            socket.close()

    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=headless)
        try:
            with browser.new_context(
                storage_state=cast(StorageState, state),
                service_workers="block",
                accept_downloads=False,
            ) as context:
                context.set_default_timeout(timeout * 1000)
                context.route("**/*", route_request)
                context.route_web_socket("**/*", route_socket)
                yield context
        finally:
            browser.close()


def login_profile(
    store: ProfileStore,
    url: str,
    name: str,
    account: str,
    *,
    allowed_origins: tuple[str, ...] = (),
    consent: bool,
    confirm: Callable[[str], bool],
    verification_selector: str | None = None,
) -> None:
    """Only the human enters secrets in the headed browser; confirmation records consent."""
    _check_launch_url(url)
    if not consent:
        raise SessionInteractionRequired(
            "consent_required", "Consent to protected session reuse is required", name
        )
    origins = tuple(
        sorted({session_origin(url), *(session_origin(item) for item in allowed_origins)})
    )
    candidate = new_profile(
        name,
        account,
        origins,
        {"cookies": [], "origins": []},
        url,
        verification_selector,
    )
    with store.lease(name, url, allow_create=True) as lease:
        previous = lease.profile
        if previous is not None:
            if not allowed_origins:
                origins = previous.origins
            if previous.account != account or previous.origins != origins:
                raise SessionInteractionRequired(
                    "scope_changed", "Use a new alias for different account/site scope", name
                )
            candidate = replace(
                previous,
                verification_selector=verification_selector or previous.verification_selector,
            )
        try:
            with _browser_context(origins, candidate.state, headless=False, timeout=30) as context:
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded")
                if not confirm(
                    f"Confirm you completed login/2FA as '{account}' for profile '{name}'"
                ):
                    raise SessionInteractionRequired(
                        "login_cancelled", "Login was not confirmed; no new state saved", name
                    )
                if session_origin(page.url) not in origins:
                    raise SessionInteractionRequired(
                        "scope_mismatch", "Login left the approved site scope", name
                    )
                if candidate.verification_selector:
                    page.locator(candidate.verification_selector).first.wait_for(state="visible")
                state = context.storage_state(indexed_db=True)
                landing = urlsplit(page.url)
                verification_url = urlunsplit(
                    (landing.scheme, landing.netloc, landing.path, "", "")
                )
                lease.commit(
                    replace(
                        candidate,
                        state=state,
                        updated_at=time.time(),
                        verification_url=verification_url,
                    )
                )
        except SessionInteractionRequired:
            raise
        except Exception:
            # Browser/SDK exceptions may contain URLs or state; do not expose their payload.
            raise SessionInteractionRequired(
                "login_failed",
                "Manual login or cleanup failed; check profile state before retrying",
                name,
            ) from None


def _redact(text: str, state: dict[str, Any]) -> str:
    secrets = [cookie.get("value", "") for cookie in state.get("cookies", [])]
    for origin in state.get("origins", []):
        secrets.extend(item.get("value", "") for item in origin.get("localStorage", []))
    for value in sorted(
        {item for item in secrets if isinstance(item, str) and item}, key=len, reverse=True
    ):
        text = text.replace(value, "[redacted]")
    return text


def fetch_profile(store: ProfileStore, name: str, url: str, *, timeout: float) -> ProfilePage:
    """Never escalate authenticated state to another engine, proxy, or sidecar."""
    with store.lease(name, url) as lease:
        profile = lease.profile
        if profile is None:
            raise SessionInteractionRequired("profile_missing", "Enroll this profile first", name)
        outcome = run_browser(
            "session-playwright",
            {
                "url": url,
                "origins": profile.origins,
                "initial_state": profile.state,
                "verification_selector": profile.verification_selector,
                "verification_url": profile.verification_url,
                "timeout": timeout,
            },
            timeout * 3 + 15,
        )
        if "error" in outcome.payload:
            err = outcome.payload["error"]
            exc = SessionInteractionRequired(
                err.get("reason", "session_unavailable"),
                err.get("message", "Signed-in fetch failed"),
                name,
            )
            exc.cleanup_confirmed = outcome.cleanup_confirmed
            exc.cleanup_diagnostic = outcome.cleanup_diagnostic
            raise exc
        result = outcome.payload["result"]
        if outcome.cleanup_confirmed is True:
            lease.commit(replace(profile, state=result["state"], updated_at=time.time()))
        return ProfilePage(
            result["html"],
            result["status"],
            name,
            outcome.cleanup_confirmed,
            outcome.cleanup_diagnostic,
        )


def _fetch_profile_page(
    url: str,
    origins: tuple[str, ...],
    initial_state: dict[str, Any],
    verification_selector: str,
    verification_url: str,
    timeout: float,
) -> dict[str, Any]:
    captured = False
    try:
        with _browser_context(
            tuple(origins), initial_state, headless=True, timeout=timeout
        ) as context:
            try:
                page = context.new_page()
                if verification_selector:
                    page.goto(verification_url, wait_until="domcontentloaded")
                    page.locator(verification_selector).first.wait_for(state="visible")
                response = page.goto(url, wait_until="domcontentloaded")
                if response is None or session_origin(page.url) not in origins:
                    raise SessionInteractionRequired(
                        "scope_mismatch", "Response left approved session scope"
                    )
                if response.status == 401:
                    raise SessionInteractionRequired(
                        "reauthentication_required", "The site requires login again"
                    )
                if response.status in {403, 429}:
                    raise SessionInteractionRequired(
                        "site_refused", "The site refused this request; no identity fallback"
                    )
                initial_path = urlsplit(url).path.lower()
                final_path = urlsplit(page.url).path.lower()
                if final_path != initial_path and any(
                    part in {"login", "signin", "sign-in"} for part in final_path.split("/")
                ):
                    raise SessionInteractionRequired(
                        "reauthentication_required", "The site redirected to login"
                    )
                state = context.storage_state(indexed_db=True)
                # Visible text omits scripts, DOM attributes and hidden authentication fields.
                text = _redact(_redact(page.locator("body").inner_text(), initial_state), state)
                title = _redact(_redact(page.title(), initial_state), state)
                if not 200 <= response.status < 300 or not text.strip():
                    raise SessionInteractionRequired(
                        "unusable_response", "No usable authenticated content returned"
                    )
                result = {
                    "html": f"<html><head><title>{html.escape(title)}</title></head>"
                    f"<body><pre>{html.escape(text)}</pre></body></html>",
                    "status": response.status,
                    "state": state,
                }
                publish({"result": result})
                captured = True
                return result
            except SessionInteractionRequired as exc:
                publish({"error": {"reason": exc.reason, "message": str(exc)}})
                captured = True
                raise
            except Exception:
                failure = SessionInteractionRequired(
                    "session_unavailable", "Session provider or signed-in verification failed"
                )
                publish({"error": {"reason": failure.reason, "message": str(failure)}})
                captured = True
                raise failure from None
    except SessionInteractionRequired:
        raise
    except Exception:
        if captured:
            cleanup_failed.set(True)
        raise
