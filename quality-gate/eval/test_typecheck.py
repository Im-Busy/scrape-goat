"""Gate: mypy type checking must pass.

Verifies that the project passes static type checking.
Configuration is read from pyproject.toml [tool.mypy].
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


def test_mypy_check(project_root, eval_config):
    """All Python source files must pass mypy type checking.

    Skips if mypy is not installed or no [tool.mypy] section in pyproject.toml.
    """
    import pytest

    pyproject = project_root / "pyproject.toml"
    if not pyproject.exists():
        pytest.skip("No pyproject.toml found — skipping mypy check")

    python_exe = _venv_python(project_root)
    args = [python_exe, "-m", "mypy"]

    if eval_config["mypy_strict"]:
        args.append("--strict")
        args.extend([str(project_root / "src"), str(project_root / "tests")])
    else:
        args.append(str(project_root / "src"))

    result = subprocess.run(
        args,
        capture_output=True,
        text=True,
        cwd=str(project_root),
    )

    errors = [line for line in result.stdout.splitlines() if line.strip()]
    assert result.returncode == 0, (
        f"mypy found {len(errors)} type error(s):\n{result.stdout}\n{result.stderr}"
    )
