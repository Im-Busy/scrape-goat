"""Session selection uses synthetic storage and SDK-shaped browser doubles."""

from __future__ import annotations

import asyncio
import json
import sys
from unittest.mock import MagicMock, Mock

import pytest

import scrape_goat.cli as cli_module
import scrape_goat.mcp_server as mcp_module
import scrape_goat.router as router_module
import scrape_goat.session_cli as session_cli
from scrape_goat.cli import EXIT_INTERACTION_REQUIRED, _result_to_dict, cli_main, run
from scrape_goat.mcp_server import create_mcp_server
from scrape_goat.profiles import ProfileStore, SessionInteractionRequired
from scrape_goat.router import ScrapeResult


def test_parser_exposes_unified_session_modes():
    parser = cli_module.build_parser()
    args = parser.parse_args(
        ["scrape", "https://example.com", "--session=work", "--session-scope=job"]
    )
    assert args.session == "work" and args.session_scope == "job"
    assert parser.parse_args(["scrape", "https://example.com"]).session == "auto"


def test_enrollment_command_never_accepts_password_or_otp(capsys):
    assert cli_main(["session", "login", "https://example.com", "--password=secret"]) == 1
    assert cli_main(["session", "login", "https://example.com", "--otp=123456"]) == 1


def test_json_serialization_never_returns_cookie_secrets():
    result = ScrapeResult(
        html="invoice",
        status_code=200,
        source="session-playwright",
        cookies=[{"name": "session", "value": "synthetic-secret"}],
        session_profile="work",
    )
    payload = _result_to_dict(result)
    assert payload["cookies"] == [] and payload["cookie_count"] == 1
    assert payload["session"]["profile"] == "work"
    assert "synthetic-secret" not in json.dumps(payload)


def test_cli_ask_noninteractive_is_machine_readable(monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(
        session_cli, "input", lambda *args: pytest.fail("hidden prompt"), raising=False
    )
    code = cli_main(["scrape", "https://example.com", "--session=ask", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_INTERACTION_REQUIRED
    assert payload["interaction_required"] and payload["error"]["reason"] == "selection_required"


def test_cli_enrollment_noninteractive_does_not_open_browser(monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(session_cli, "login_profile", lambda *a, **k: pytest.fail("browser"))
    code = cli_main(
        [
            "session",
            "login",
            "https://example.com",
            "--session=work",
            "--account=work",
        ]
    )
    assert code == EXIT_INTERACTION_REQUIRED
    assert json.loads(capsys.readouterr().err)["interaction_required"]


def test_cli_login_prompts_for_consent_and_human_completion(monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(session_cli, "_confirm", lambda _: True)
    login = Mock()
    monkeypatch.setattr(session_cli, "login_profile", login)
    store = MagicMock()
    store.lease.return_value.__enter__.return_value.profile = None
    monkeypatch.setattr(session_cli, "ProfileStore", lambda: store)
    assert (
        cli_main(
            [
                "session",
                "login",
                "https://example.com",
                "--session=work",
                "--account=work-account",
                "--remember-for=project-a",
            ]
        )
        == 0
    )
    assert login.call_args.kwargs["consent"] is True
    store.bind.assert_called_once_with("work", "https://example.com", "project-a")
    assert "saved" in capsys.readouterr().out


def test_programmatic_helper_passes_session_options_without_prompt(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(cli_module, "ScrapeRouter", factory)
    factory.return_value.get.return_value = ScrapeResult("ok", 200, "stub")
    assert (
        run(
            "https://example.com", session="work", session_scope="project", require_auth=True
        ).exit_code
        == 0
    )
    assert factory.call_args.kwargs["session"] == "work"
    assert factory.call_args.kwargs["session_scope"] == "project"
    assert factory.call_args.kwargs["require_auth"] is True


def test_missing_profile_fails_before_any_engine(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SCRAPE_GOAT_SESSION_DIR", str(tmp_path / "absent"))
    monkeypatch.setattr(
        router_module.RobotsCache,
        "can_fetch",
        lambda *a, **k: pytest.fail("robots request"),
    )
    monkeypatch.setattr(
        router_module, "ENGINES", [("curl_cffi_cached", lambda **k: pytest.fail("network"))]
    )
    code = cli_main(["scrape", "https://example.com", "--session=work", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_INTERACTION_REQUIRED
    assert payload["interaction_required"] and payload["error"]["reason"] == "profile_missing"


def test_mcp_selection_required_never_calls_terminal_input(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("hidden prompt"))
    tool = create_mcp_server()._tool_manager._tools["scrape"]
    payload = asyncio.run(tool.fn(url="https://example.com", session="ask"))
    assert payload["interaction_required"]
    assert payload["error"]["reason"] == "selection_required"


def test_mcp_propagates_session_without_exposing_cookie_value(monkeypatch):
    fake = Mock(
        return_value=cli_module.RunResult(
            ScrapeResult(
                "content",
                200,
                "session-playwright",
                cookies=[{"name": "fixture", "value": "synthetic-secret"}],
                session_profile="work",
            ),
            0,
        )
    )
    monkeypatch.setattr(mcp_module, "run", fake)
    tool = create_mcp_server()._tool_manager._tools["scrape"]
    payload = asyncio.run(tool.fn(url="https://example.com", session="work", session_scope="job"))
    assert fake.call_args.kwargs["session"] == "work"
    assert fake.call_args.kwargs["session_scope"] == "job"
    assert payload["cookies"] == [] and "synthetic-secret" not in json.dumps(payload)


def test_mcp_interaction_error_does_not_masquerade_as_empty_success(monkeypatch):
    monkeypatch.setattr(
        mcp_module,
        "run",
        Mock(
            side_effect=SessionInteractionRequired(
                "reauthentication_required",
                "The site requires login again",
                "work",
            )
        ),
    )
    tool = create_mcp_server()._tool_manager._tools["scrape"]
    payload = asyncio.run(tool.fn(url="https://example.com", session="work"))
    assert payload["ok"] is False and payload["interaction_required"]
    assert payload["session"]["profile"] == "work"


def test_auto_authenticated_tty_prompts_only_on_missing_selection(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    store = Mock()
    store.resolve.side_effect = SessionInteractionRequired("selection_required", "Select profile")
    monkeypatch.setattr(session_cli, "ProfileStore", lambda: store)
    choose = Mock(return_value="work")
    monkeypatch.setattr(session_cli, "choose_session", choose)
    assert (
        session_cli.select_for_cli(
            "https://example.com",
            "auto",
            "project",
            require_auth=True,
            json_mode=False,
        )
        == "work"
    )
    choose.assert_called_once()
    store.resolve.side_effect = None
    store.resolve.return_value = "work"
    choose.reset_mock()
    assert (
        session_cli.select_for_cli(
            "https://example.com",
            "auto",
            "project",
            require_auth=True,
            json_mode=False,
        )
        == "work"
    )
    choose.assert_not_called()


def test_auto_json_or_public_work_never_prompts(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(session_cli, "choose_session", lambda *a: pytest.fail("prompt"))
    with pytest.raises(SessionInteractionRequired) as exc:
        session_cli.select_for_cli(
            "https://example.com",
            "ask",
            None,
            require_auth=False,
            json_mode=True,
        )
    assert exc.value.reason == "selection_required"
    assert (
        session_cli.select_for_cli(
            "https://example.com",
            "auto",
            None,
            require_auth=True,
            json_mode=True,
        )
        == "auto"
    )
    assert (
        session_cli.select_for_cli(
            "https://example.com",
            "auto",
            None,
            require_auth=False,
            json_mode=False,
        )
        == "auto"
    )
