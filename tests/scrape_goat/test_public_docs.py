"""Check changed public docs against the live checkout, without remote access."""

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "relative",
    ["README.md", "CONTRIBUTING.md", "CHANGELOG.md", "docs/INSTALL.md", "quality-gate/README.md"],
)
def test_public_doc_local_links_resolve(relative):
    path = ROOT / relative
    assert path.is_file()
    for target in re.findall(r"\]\(([^)]+)\)", path.read_text(encoding="utf-8")):
        if target.startswith(("https://", "http://", "mailto:", "#")):
            continue
        assert (path.parent / target.split("#")[0]).exists(), f"{relative}: {target}"


def test_documented_verifiers_and_extras_exist():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert all(
        not dep.startswith(("cloakbrowser", "seleniumbase"))
        for dep in config["project"]["dependencies"]
    )
    assert any(dep.startswith("bandit") for dep in config["dependency-groups"]["dev"])
    assert config["project"]["optional-dependencies"]["browser"]
    assert config["tool"]["mypy"].get("ignore_errors", False) is False
    assert config["tool"]["mypy"]["files"] == ["src"]
    assert config["tool"]["mypy"]["check_untyped_defs"] is True
    for override in config["tool"]["mypy"].get("overrides", []):
        assert override.get("ignore_errors", False) is False
    for relative in [
        "quality-gate/scripts/run-eval.py",
        "quality-gate/eval/test_lint.py",
        "quality-gate/eval/test_typecheck.py",
        "quality-gate/eval/test_structure.py",
        "quality-gate/eval/test_coverage.py",
        "quality-gate/eval/test_security.py",
        "tests/scrape_goat/test_live_engines.py",
        "tests/scrape_goat/test_quality_gate.py",
        "tests/scrape_goat/test_regressions.py",
        "tests/scrape_goat/test_runtime_contracts.py",
    ]:
        assert (ROOT / relative).is_file()
