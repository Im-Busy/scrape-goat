"""Shared fixtures for quality-gate evaluation tests.

All tests in this directory use these fixtures to locate the project root
and access the eval configuration without hardcoding paths.
"""

from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def project_root() -> Path:
    """Absolute path to the project root directory.

    Resolves from this file's location: eval/ → quality-gate/ → project root.
    """
    return Path(__file__).resolve().parent.parent.parent


@pytest.fixture(scope="session")
def eval_config() -> dict:
    """Evaluation gate configuration.

    Override values via environment variables:
        EVAL_MIN_COVERAGE=70
        EVAL_SKIP_SECURITY=true
        EVAL_MYPY_STRICT=1

    Returns:
        dict with keys: min_coverage, ruff_exit_zero, mypy_strict,
                        skip_security, max_module_lines

    The 50% coverage and 800-line defaults are retained project thresholds.
    Deterministic SDK doubles test browser adapters without installing browsers;
    opt-in live probes separately test runtime readiness. Only Byparr requires
    an external service. See quality-gate/README.md for current limitations.
    """
    import os

    return {
        # Retained threshold; this is not a claim that 80% is achieved.
        "min_coverage": int(os.getenv("EVAL_MIN_COVERAGE", "50")),
        "ruff_exit_zero": os.getenv("EVAL_RUFF_EXIT_ZERO", "").lower() in ("1", "true", "yes"),
        "mypy_strict": os.getenv("EVAL_MYPY_STRICT", "").lower() in ("1", "true", "yes"),
        "skip_security": os.getenv("EVAL_SKIP_SECURITY", "false").lower() in ("1", "true", "yes"),
        # Retained project limit; splitting modules is outside the runtime repair.
        "max_module_lines": int(os.getenv("EVAL_MAX_MODULE_LINES", "800")),
    }
