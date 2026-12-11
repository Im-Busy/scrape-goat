"""Keep current operator guidance aligned with the executable gate defaults."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def gate_defaults():
    spec = importlib.util.spec_from_file_location(
        "migration_eval_config", ROOT / "quality-gate" / "eval" / "conftest.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.eval_config.__wrapped__()


def test_current_guidance_matches_default_gates(monkeypatch):
    for name in ("EVAL_MIN_COVERAGE", "EVAL_MAX_MODULE_LINES", "EVAL_SKIP_SECURITY"):
        monkeypatch.delenv(name, raising=False)
    config = gate_defaults()
    assert config["min_coverage"] == 50
    assert config["max_module_lines"] == 800
    assert config["skip_security"] is False

    guide = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert f"modules <= {config['max_module_lines']} lines" in guide
    assert f"coverage >= {config['min_coverage']}%" in guide
    security_row = next(line for line in guide.splitlines() if "| **security** |" in line)
    assert "| Yes (default) |" in security_row
    assert "uv run --no-sync python quality-gate/scripts/run-eval.py" in guide


@pytest.mark.parametrize(
    "variable,value,key,expected",
    [
        ("EVAL_MIN_COVERAGE", "70", "min_coverage", 70),
        ("EVAL_MAX_MODULE_LINES", "600", "max_module_lines", 600),
        ("EVAL_SKIP_SECURITY", "true", "skip_security", True),
        ("EVAL_SKIP_SECURITY", "false", "skip_security", False),
    ],
)
def test_explicit_gate_overrides_remain_available(monkeypatch, variable, value, key, expected):
    monkeypatch.setenv(variable, value)
    assert gate_defaults()[key] == expected
