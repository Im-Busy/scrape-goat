"""Offline guardrails for source paths and package entry-point dependencies."""

import ast
import re
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src" / "scrape_goat"
PARENT_ESCAPE = re.compile(r"(?<![.\w])\.\.[\\/]")
CDEV_LITERAL = re.compile(r"(?i)\bc:[\\/]+dev(?:[\\/]|$)")


def test_source_literals_do_not_escape_the_project():
    violations = []
    for path in SOURCE.glob("**/*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if PARENT_ESCAPE.search(node.value) or CDEV_LITERAL.search(node.value):
                    violations.append(f"{path.name}:{node.lineno}")
    assert not violations, violations


def test_core_modules_do_not_import_cli_or_mcp_entry_points():
    violations = []
    core = (
        "_bounded_http",
        "_bounded_route",
        "_browser_worker",
        "_outcome",
        "classifier",
        "engines",
        "errors",
        "profile_browser",
        "profiles",
        "router",
        "session",
        "workflow",
    )
    forbidden = {"cli", "mcp_server", "__main__", "_cli_parser", "_mcp_worker"}
    for name in core:
        for node in ast.walk(ast.parse((SOURCE / f"{name}.py").read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imports = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.module == "scrape_goat" or (node.level and node.module is None):
                    imports = [f"scrape_goat.{alias.name}" for alias in node.names]
                else:
                    prefix = "scrape_goat." if node.level else ""
                    imports = [prefix + (node.module or "")]
            else:
                continue
            for imported in imports:
                if imported.startswith("scrape_goat.") and imported.split(".")[1] in forbidden:
                    violations.append(f"{name}:{node.lineno} imports {imported}")
    assert not violations, violations
