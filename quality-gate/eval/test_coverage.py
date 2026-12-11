"""Gate: test coverage must meet the minimum threshold.

Runs the full test suite with coverage measurement and verifies
the total coverage percentage meets the configured minimum.
"""

import json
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


def test_coverage_threshold(project_root, eval_config, tmp_path):
    """All tests pass AND coverage meets the minimum threshold.

    Runs: <venv python> -m pytest --cov=src --cov-report=json tests/
    Then reads the JSON report and checks total coverage.

    Uses the venv Python directly (not ``uv run``) to avoid the
    Windows trampoline path-canonicalization bug.
    """
    coverage_file = tmp_path / "coverage.json"
    python_exe = _venv_python(project_root)

    result = subprocess.run(
        [
            python_exe, "-m", "pytest",
            "--cov=src",
            f"--cov-report=json:{coverage_file}",
            "--cov-report=term",
            "--cov-fail-under=1",
            str(project_root / "tests"),
        ],
        capture_output=True,
        text=True,
        cwd=str(project_root),
    )

    assert result.returncode == 0, (
        f"Tests failed or coverage collection failed:\n{result.stdout}\n{result.stderr}"
    )

    assert coverage_file.exists(), "Coverage report not generated; check pytest-cov installation"

    data = json.loads(coverage_file.read_text())
    total = data.get("totals", {}).get("percent_covered", 0)
    minimum = eval_config.get("min_coverage", 80)

    assert total >= minimum, (
        f"Coverage {total:.1f}% is below the minimum threshold of {minimum}%\n"
        f"Add tests to raise coverage or run with: EVAL_MIN_COVERAGE={int(total)} uv run pytest eval/"
    )


def test_all_tests_pass_without_coverage(project_root):
    """Fast sanity check: all tests pass.

    Runs without coverage overhead. Separate from the coverage gate
    so that a coverage configuration error doesn't hide test failures.
    """
    python_exe = _venv_python(project_root)
    result = subprocess.run(
        [python_exe, "-m", "pytest", str(project_root / "tests"), "-q", "--no-header"],
        capture_output=True,
        text=True,
        cwd=str(project_root),
    )

    assert result.returncode == 0, (
        f"Tests failed:\n{result.stdout}\n{result.stderr}"
    )
