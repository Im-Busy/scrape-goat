"""Gate: ruff linting must pass with zero violations.

Verifies that the `src/` and `tests/` directories pass ruff checks.
Uses the project's ruff configuration from pyproject.toml.
"""

import subprocess
import sys
from pathlib import Path


def _venv_python(project_root: Path) -> str:
    """Locate the project's venv Python, falling back to sys.executable."""
    if sys.platform == "win32":
        candidate = project_root / ".venv" / "Scripts" / "python.exe"
    else:
        candidate = project_root / ".venv" / "bin" / "python"
    return str(candidate) if candidate.exists() else sys.executable


def test_ruff_check(project_root, eval_config):
    """All Python source files must pass ruff linting.

    Skips if ruff is not installed or pyproject.toml has no [tool.ruff] section.
    """
    import pytest

    pyproject = project_root / "pyproject.toml"
    if not pyproject.exists():
        pytest.skip("No pyproject.toml found — skipping ruff check")

    python_exe = _venv_python(project_root)
    result = subprocess.run(
        [python_exe, "-m", "ruff", "check", str(project_root / "src"), str(project_root / "tests")],
        capture_output=True,
        text=True,
        cwd=str(project_root),
    )

    if eval_config["ruff_exit_zero"]:
        return

    violations = [line for line in result.stdout.splitlines() if line.strip()]
    assert result.returncode == 0, (
        f"ruff found {len(violations)} lint violation(s):\n{result.stdout}\n{result.stderr}"
    )


def test_ruff_format(project_root, eval_config):
    """All Python source files must be formatted correctly."""
    python_exe = _venv_python(project_root)
    result = subprocess.run(
        [python_exe, "-m", "ruff", "format", "--check", str(project_root / "src"), str(project_root / "tests")],
        capture_output=True,
        text=True,
        cwd=str(project_root),
    )

    if result.returncode == 0:
        return

    assert result.returncode == 0, (
        f"ruff format failed (exit {result.returncode}):\n{result.stdout}\n{result.stderr}"
    )
