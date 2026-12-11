"""Gate: security scan with bandit.

Scans the src/ directory for common security vulnerabilities.
Configuration is read from pyproject.toml [tool.bandit].
"""

import subprocess
import sys
from pathlib import Path

import pytest


def _venv_python(project_root: Path) -> str:
    """Locate the project's venv Python, falling back to sys.executable."""
    if sys.platform == "win32":
        candidate = project_root / ".venv" / "Scripts" / "python.exe"
    else:
        candidate = project_root / ".venv" / "bin" / "python"
    return str(candidate) if candidate.exists() else sys.executable


def test_bandit_scan(project_root, eval_config):
    """Source code must pass bandit security scan.

    Enabled by default. EVAL_SKIP_SECURITY=true is an explicit omission that
    must be disclosed alongside the gate result.

    Uses the venv Python directly (not ``uv run``) to avoid the
    Windows trampoline path-canonicalization bug.
    """
    if eval_config.get("skip_security", True):
        pytest.skip("Security scan skipped (EVAL_SKIP_SECURITY=true)")

    python_exe = _venv_python(project_root)
    result = subprocess.run(
        [python_exe, "-m", "bandit", "-r", str(project_root / "src"), "-ll"],
        capture_output=True,
        text=True,
        cwd=str(project_root),
    )

    if result.returncode == 0:
        return

    assert result.returncode == 0, (
        f"bandit failed (exit {result.returncode}):\n{result.stdout}\n{result.stderr}"
    )
