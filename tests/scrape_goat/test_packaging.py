"""Static checks for the source checkout's container packaging inputs."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_container_uses_locked_project_and_matching_python_runtime():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    stages = re.findall(r"(?im)^FROM\s+(\S+)\s+AS\s+(\w+)\s*$", dockerfile)

    assert stages == [
        ("${UV_IMAGE}", "uv_binary"),
        ("${PYTHON_IMAGE}", "builder"),
        ("${PYTHON_IMAGE}", "runtime"),
    ]
    assert "COPY pyproject.toml uv.lock README.md LICENSE ./" in dockerfile
    assert "COPY src/scrape_goat/ ./src/scrape_goat/" in dockerfile
    assert "uv sync --locked --no-dev --no-editable" in dockerfile
    assert "UV_OFFLINE=1" in dockerfile
    assert "UV_PYTHON_DOWNLOADS=never" in dockerfile
    assert "COPY --from=builder /opt/venv /opt/venv" in dockerfile
    assert any(dep.startswith("scrapling[all]") for dep in project["project"]["dependencies"])
    assert set(project["project"]["scripts"]) >= {"scrape-goat", "scrape-goat-mcp"}


def test_container_context_lists_only_current_build_inputs():
    patterns = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert patterns[0] == "**"
    for path in (
        "Dockerfile",
        ".dockerignore",
        "pyproject.toml",
        "uv.lock",
        "README.md",
        "LICENSE",
    ):
        assert f"!{path}" in patterns
        assert (ROOT / path).is_file()
    assert "!src/scrape_goat/*.py" in patterns
    assert "!src/scrape_goat/py.typed" in patterns
    assert "src/scrape_goat/.*" in patterns
    package_files = list((ROOT / "src/scrape_goat").iterdir())
    assert (ROOT / "src/scrape_goat/py.typed").is_file()
    assert all(
        path.name == "__pycache__"
        or (path.is_file() and (path.suffix == ".py" or path.name == "py.typed"))
        for path in package_files
    )


def test_container_documents_nonroot_state_and_separate_request_bounds():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert "USER 65532:65532" in dockerfile
    assert "mkdir -p /home/scrape-goat/state" in dockerfile
    assert 'ENTRYPOINT ["/opt/venv/bin/scrape-goat"]' in dockerfile
    assert "--entrypoint /opt/venv/bin/scrape-goat-mcp" in readme
    assert "--session none" in readme
    assert "--max-tier 2" in readme
    assert "--cache-dir /home/scrape-goat/state" in readme
    assert "does not enforce an HTTP ceiling" in readme
