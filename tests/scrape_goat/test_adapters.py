"""Smoke tests for agent-platform adapter files.

Run with:  uv run pytest tests/scrape_goat/test_adapters.py -v

Covers:
    - The canonical neutral skill exists; absent local harness adapters are optional
    - Each contains required marker strings (name, invocation, tier table)
    - Each is valid UTF-8 text
    - OpenCode agent file contains required top-level fields
    - server.json is valid JSON and has required schema fields
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# Project root — one level up from tests/scrape_goat/
PROJECT_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Adapter file paths
# ---------------------------------------------------------------------------

ADAPTER_PATHS = {
    "codex": PROJECT_ROOT / "agents" / "skills" / "scrape-goat" / "SKILL.md",
    "claude_code": PROJECT_ROOT / ".claude" / "skills" / "scrape-goat" / "SKILL.md",
    "opencode": PROJECT_ROOT / ".opencode" / "agents" / "scrape-goat.md",
    "cursor": PROJECT_ROOT / ".cursor" / "skills" / "scrape-goat" / "SKILL.md",
}

SERVER_JSON_PATH = PROJECT_ROOT / "server.json"


def _adapter_path(platform: str) -> Path:
    """Require the neutral skill; validate local adapters only when present."""
    path = ADAPTER_PATHS[platform]
    if platform != "codex" and not path.exists():
        pytest.skip(f"Optional local {platform} adapter is not distributed")
    assert path.is_file(), f"Adapter file missing or invalid: {path}"
    return path


# ---------------------------------------------------------------------------
# File existence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("platform", list(ADAPTER_PATHS.keys()))
def test_adapter_file_exists(platform):
    """TC-1: Canonical skill is required; local adapters are checked when present."""
    path = _adapter_path(platform)
    assert path.exists(), f"Adapter file missing: {path}"


def test_server_json_exists():
    """TC-2: server.json exists at project root."""
    assert SERVER_JSON_PATH.exists()


# ---------------------------------------------------------------------------
# File content shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["codex", "claude_code", "cursor"])
def test_skill_md_has_front_matter(platform):
    """TC-3: Codex / Claude Code / Cursor SKILL.md files have YAML front matter."""
    path = _adapter_path(platform)
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---"), f"{platform} SKILL.md must start with YAML front matter (---)"
    # Find closing ---
    lines = text.splitlines()
    closing = None
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            closing = i
            break
    assert closing is not None, f"{platform} SKILL.md must have closing --- in front matter"


@pytest.mark.parametrize("platform", ["codex", "claude_code", "cursor"])
def test_skill_md_mentions_scrape_command(platform):
    """TC-4: Each SKILL.md mentions the CLI scrape command."""
    path = _adapter_path(platform)
    text = path.read_text(encoding="utf-8")
    assert "scrape" in text.lower(), f"{platform} SKILL.md must mention 'scrape' command"


@pytest.mark.parametrize("platform", ["codex", "claude_code", "cursor"])
def test_skill_md_mentions_all_six_tiers(platform):
    """TC-5: Each SKILL.md mentions all six engine tiers."""
    path = _adapter_path(platform)
    text = path.read_text(encoding="utf-8")
    expected_engines = [
        "curl_cffi_cached",
        "curl_cffi_fresh",
        "scrapling",
        "seleniumbase",
        "cloakbrowser",
        "byparr",
    ]
    for engine in expected_engines:
        assert engine in text, f"{platform} SKILL.md must mention engine '{engine}'"


@pytest.mark.parametrize("platform", ["codex", "claude_code", "cursor"])
def test_skill_md_has_json_output_section(platform):
    """TC-6: Each SKILL.md documents the JSON output schema."""
    path = _adapter_path(platform)
    text = path.read_text(encoding="utf-8")
    assert '"ok"' in text or '"status_code"' in text, (
        f"{platform} SKILL.md must document the JSON output schema"
    )


@pytest.mark.parametrize("platform", ["codex", "claude_code", "cursor"])
def test_skill_md_has_exit_codes_section(platform):
    """TC-7: Each SKILL.md documents the CLI exit codes."""
    path = _adapter_path(platform)
    text = path.read_text(encoding="utf-8")
    assert "exit code" in text.lower() or "exit_code" in text.lower(), (
        f"{platform} SKILL.md must document exit codes"
    )


def test_opencode_agent_has_name_field():
    """TC-8: OpenCode agent file contains 'name: scrape-goat'."""
    path = _adapter_path("opencode")
    text = path.read_text(encoding="utf-8")
    assert "name: scrape-goat" in text, "OpenCode agent file must contain 'name: scrape-goat'"


def test_opencode_agent_has_tools_section():
    """TC-9: OpenCode agent file contains 'tools:' block."""
    path = _adapter_path("opencode")
    text = path.read_text(encoding="utf-8")
    assert "tools:" in text, "OpenCode agent file must contain 'tools:' block"


def test_opencode_agent_has_prompt_section():
    """TC-10: OpenCode agent file contains 'prompt:' block."""
    path = _adapter_path("opencode")
    text = path.read_text(encoding="utf-8")
    assert "prompt:" in text, "OpenCode agent file must contain 'prompt:' block"


def test_opencode_agent_mentions_all_tiers():
    """TC-11: OpenCode agent file mentions all six tiers."""
    path = _adapter_path("opencode")
    text = path.read_text(encoding="utf-8")
    expected_engines = [
        "curl_cffi_cached",
        "curl_cffi_fresh",
        "scrapling",
        "seleniumbase",
        "cloakbrowser",
        "byparr",
    ]
    for engine in expected_engines:
        assert engine in text, f"OpenCode agent file must mention engine '{engine}'"


# ---------------------------------------------------------------------------
# server.json
# ---------------------------------------------------------------------------


def test_server_json_is_valid_json():
    """TC-12: server.json parses as valid JSON."""
    text = SERVER_JSON_PATH.read_text(encoding="utf-8")
    data = json.loads(text)
    assert isinstance(data, dict)


def test_server_json_has_required_fields():
    """TC-13: server.json has required MCP registry fields."""
    data = json.loads(SERVER_JSON_PATH.read_text(encoding="utf-8"))
    assert "name" in data, "server.json must have 'name' field"
    assert "title" in data, "server.json must have 'title' field"
    assert "description" in data, "server.json must have 'description' field"
    assert "version" in data, "server.json must have 'version' field"
    assert "packages" in data, "server.json must have 'packages' field"
    assert isinstance(data["packages"], list)
    # The project is source-checkout-first until its intended public package
    # is created. An empty package list is valid for this draft metadata.


def test_server_json_packages_or_explicit_draft():
    """Registry packages are usable declarations, or explicitly unpublished."""
    data = json.loads(SERVER_JSON_PATH.read_text(encoding="utf-8"))
    if not data["packages"]:
        metadata = data["_meta"]["io.modelcontextprotocol.registry/publisher-provided"]
        assert metadata["publicationStatus"] == "draft"
        assert (PROJECT_ROOT / metadata["sourceSetup"]).is_file()
    else:
        for pkg in data["packages"]:
            assert {"registryType", "identifier", "transport"} <= pkg.keys()


def test_server_json_packages_have_transport():
    """TC-15: Each server.json package declares a transport type."""
    data = json.loads(SERVER_JSON_PATH.read_text(encoding="utf-8"))
    for pkg in data["packages"]:
        assert "transport" in pkg, f"server.json package must have 'transport': {pkg}"
        assert "type" in pkg["transport"], f"server.json transport must have 'type': {pkg}"


def test_canonical_skill_portable_contract():
    path = _adapter_path("codex")
    text = path.read_text(encoding="utf-8")
    assert "name: scrape-goat" in text
    assert "Do NOT use" in text
    assert not re.search(r"[A-Za-z]:[\\/]", text)
    assert not re.search(r"~\d+s\b", text)
    assert "| 4 | Reserved (not currently emitted) |" in text
    assert "robots.txt is respected by default" in text
    assert "readiness" in text and "retry_history" in text and "source" in text
    for target in re.findall(r"\]\(([^)]+)\)", text):
        assert not target.startswith(("/", "http://", "https://"))
        assert (path.parent / target).is_file(), target


def test_canonical_skill_absence_is_failure(monkeypatch, tmp_path):
    monkeypatch.setitem(ADAPTER_PATHS, "codex", tmp_path / "missing.md")
    with pytest.raises(AssertionError, match="Adapter file missing"):
        _adapter_path("codex")


def test_portable_snapshot_without_local_adapters(tmp_path):
    """Run this suite on a projected public tree with no local harness folders."""
    snapshot = tmp_path / "portable"
    paths = [
        "tests/scrape_goat/test_adapters.py",
        "agents/skills/scrape-goat/SKILL.md",
        "server.json",
        "README.md",
        "docs/INSTALL.md",
        "src/scrape_goat/cli.py",
    ]
    for relative in paths:
        destination = snapshot / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PROJECT_ROOT / relative, destination)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/scrape_goat/test_adapters.py",
            "-q",
            "--tb=short",
            "-k",
            "not portable_snapshot",
        ],
        cwd=snapshot,
        env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    print(f"Portable snapshot (no local adapters):\n{result.stdout}")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "17 skipped" in result.stdout, result.stdout
    assert not any((snapshot / folder).exists() for folder in (".claude", ".cursor", ".opencode"))
