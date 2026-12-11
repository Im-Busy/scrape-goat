"""Interactive profile enrollment; never called by MCP or unattended jobs."""

from __future__ import annotations

import argparse
import sys

from scrape_goat.profile_browser import login_profile
from scrape_goat.profiles import ProfileStore, SessionInteractionRequired, profile_name


def add_session_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("session", help="Manage user-approved account sessions")
    commands = parser.add_subparsers(dest="session_command")
    login = commands.add_parser(
        "login", help="Manually sign in and consent to protected session reuse"
    )
    login.add_argument("url")
    login.add_argument("--session", required=True, dest="profile")
    login.add_argument("--account", required=True, help="Non-secret account/tenant label")
    login.add_argument(
        "--allow-origin",
        action="append",
        default=[],
        help="Additional exact HTTPS login/CDN origin",
    )
    login.add_argument("--remember-for", help="Bind this profile to a task/project scope")
    login.add_argument(
        "--signed-in-selector", help="Visible selector used to check signed-in state"
    )


def _confirm(message: str) -> bool:
    return input(f"{message} [y/N]: ").strip().lower() in {"y", "yes"}


def session_command(args: argparse.Namespace) -> int:
    if args.session_command != "login":
        raise ValueError("Use session login to enroll or reauthenticate an account")
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise SessionInteractionRequired(
            "interactive_login_required", "Run session login in an interactive terminal"
        )
    name = profile_name(args.profile)
    store = ProfileStore()
    consent_exists = False
    try:
        with store.lease(name, args.url) as lease:
            consent_exists = lease.profile is not None and lease.profile.account == args.account
    except SessionInteractionRequired as exc:
        if exc.reason != "profile_missing":
            raise
    if not consent_exists and not _confirm(
        f"Store/reuse OS-protected state for profile '{name}' and account '{args.account}'"
    ):
        raise SessionInteractionRequired("consent_required", "No session state was saved", name)
    sys.stderr.write(
        "Enter credentials and MFA only in the separate browser, never in this terminal.\n"
    )
    login_profile(
        store,
        args.url,
        name,
        args.account,
        allowed_origins=tuple(args.allow_origin),
        consent=True,
        confirm=_confirm,
        verification_selector=args.signed_in_selector,
    )
    if args.remember_for:
        store.bind(name, args.url, args.remember_for)
    sys.stdout.write(
        f"Session profile '{name}' saved. No credentials are included in this output.\n"
    )
    return 0


def choose_session(url: str, scope: str | None) -> str:
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise SessionInteractionRequired(
            "selection_required", "Select --session=none or an enrolled profile"
        )
    # No automatic inventory or account guessing; the user supplies an alias.
    answer = input("Session: 'none', an enrolled profile alias, or 'login': ").strip()
    if answer == "none":
        return answer
    if answer == "login":
        alias = profile_name(input("New/reusable profile alias: ").strip())
        account = input("Non-secret account/tenant label: ").strip()
        additional = input("Additional approved HTTPS login origins, comma-separated (or empty): ")
        args = argparse.Namespace(
            session_command="login",
            url=url,
            profile=alias,
            account=account,
            allow_origin=[item.strip() for item in additional.split(",") if item.strip()],
            remember_for=None,
            signed_in_selector=None,
        )
        session_command(args)
        answer = alias
    else:
        answer = profile_name(answer)
    if scope and _confirm(f"Remember this profile for scope '{scope}' and this exact site"):
        ProfileStore().bind(answer, url, scope)
    return answer


def select_for_cli(
    url: str,
    selection: str,
    scope: str | None,
    *,
    require_auth: bool,
    json_mode: bool,
) -> str:
    if selection == "ask":
        if json_mode:
            raise SessionInteractionRequired(
                "selection_required",
                "Select an enrolled profile or use --session=ask in a non-JSON terminal",
            )
        return choose_session(url, scope)
    if (
        selection == "auto"
        and require_auth
        and not json_mode
        and sys.stdin.isatty()
        and sys.stderr.isatty()
    ):
        try:
            return ProfileStore().resolve(url, scope=scope, require_auth=True) or selection
        except SessionInteractionRequired as exc:
            if exc.reason not in {"selection_required", "ambiguous_profile"}:
                raise
            return choose_session(url, scope)
    return selection
