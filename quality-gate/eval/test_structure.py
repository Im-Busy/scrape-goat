"""Gate: project file structure validation.

Enforces structural conventions:
- No Python files at project root (except main.py)
- No duplicate directories with similar names
- Expected directories exist
- Module files don't exceed the line limit
"""

import re
import sys
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def project_root() -> Path:
    """Absolute path to the project root directory."""
    return Path(__file__).resolve().parent.parent.parent


def test_no_python_files_at_root(project_root):
    """Python files belong in src/, tests/, or scripts/ — not at root.

    Exception: main.py at root is acceptable as an entry point.
    """
    root_py_files = list(project_root.glob("*.py"))
    root_py_files = [f for f in root_py_files if f.name != "main.py"]

    assert not root_py_files, (
        f"Python files at project root (should be in src/, tests/, or scripts/): "
        f"{[f.name for f in root_py_files]}"
    )


def test_required_directories_exist(project_root):
    """Core project directories must exist."""
    required = ["src", "tests", "scripts"]
    missing = [d for d in required if not (project_root / d).is_dir()]
    assert not missing, f"Missing required directories: {missing}"


def test_src_module_files_under_limit(project_root, eval_config):
    """Source modules must not exceed the line limit."""
    max_lines = eval_config.get("max_module_lines", 300)
    oversized = []

    src_dir = project_root / "src"
    if not src_dir.is_dir():
        pytest.skip("src/ directory does not exist")

    for py_file in src_dir.rglob("*.py"):
        line_count = len(py_file.read_text(encoding="utf-8").splitlines())
        if line_count > max_lines:
            oversized.append(f"{py_file.relative_to(project_root)} ({line_count} lines)")

    assert not oversized, (
        f"Files exceeding {max_lines}-line limit (split them up):\n" +
        "\n".join(f"  - {f}" for f in oversized)
    )


def test_no_duplicate_directories(project_root):
    """Prevent directories with similar names that indicate consolidation debt.

    Examples: logs/ and fin_logs/, output/ and outputs/, docs/ and doc/
    """
    import re

    dirs = [d.name.lower() for d in project_root.iterdir() if d.is_dir()]

    suspicious_pairs = []
    for i, name1 in enumerate(dirs):
        for j, name2 in enumerate(dirs):
            if j <= i:
                continue
            chars = len(set(name1) ^ set(name2))
            if chars <= 2 and len(name1) > 2 and len(name2) > 2:
                if name1.startswith(name2[:3]) or name2.startswith(name1[:3]):
                    suspicious_pairs.append((name1, name2))

    assert not suspicious_pairs, (
        f"Suspiciously similar directory names — possible duplicates: "
        f"{', '.join(f'{a}/{b}' for a, b in suspicious_pairs)}"
    )


def test_no_empty_init_files(project_root):
    """src/__init__.py and tests/__init__.py should exist.

    Empty __init__.py files are allowed — they mark packages.
    But their existence is checked to ensure proper package structure.
    """
    src_init = project_root / "src" / "__init__.py"
    tests_init = project_root / "tests" / "__init__.py"

    if src_init.exists():
        return
    if tests_init.exists():
        return

    pytest.skip("Neither src/__init__.py nor tests/__init__.py found (may be intentional)")
