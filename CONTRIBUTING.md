# Contributing to scrape-goat

scrape-goat is an MIT-licensed project in pre-release source development.
See [Support](SUPPORT.md) for the maintainer contact.

## Quick start

Install Python 3.13+ and uv. From the root of an existing source checkout:

```bash
uv sync --group dev
uv run scrape-goat version
uv run scrape-goat engines --json
```

The engine inventory checks Python imports, not browser or service readiness.
See [installation](docs/INSTALL.md) for browser binaries and the optional Byparr
sidecar. A source version is not evidence of an available registry release.

## Project rules

- **Coding standards:** type hints on signatures, `pathlib.Path` over
  `os.path`, and import guards on optional dependencies. Prefer modules under
  300 lines; the existing structure gate has an 800-line cap.
- **Testing:** every new public function gets at least one test.
  Tests mirror source structure:
  `src/scrape_goat/<module>.py` → `tests/scrape_goat/test_<module>.py`.
- **Quality gate:** run all five gates (`lint`, `typecheck`, `structure`,
  `coverage`, `security`) before sharing a change. Report failures and skipped
  checks rather than claiming an incomplete run passed.
  See [quality-gate/README.md](quality-gate/README.md) for actual thresholds
  and the source typing contract.

```bash
uv run quality-gate/scripts/run-eval.py            # all 5 gates
uv run quality-gate/scripts/run-eval.py --fast     # lint + typecheck + structure only
uv run pytest                                    # deterministic suite
uv run pytest --cov=src --cov-report=term          # suite with coverage
```

The harness fails on missing checkers and nonzero exits, not only on recognized
diagnostic text. Bandit is part of the dev group and enabled by default.
`uv run --no-sync python -m mypy src` checks source without broad error
suppression. Keep SDK-specific casts at documented boundaries; do not mask
source errors with `ignore_errors` or module-wide type ignores.

For engine changes, run `tests/scrape_goat/test_regressions.py` and
`tests/scrape_goat/test_runtime_contracts.py`. These use SDK-shaped doubles and
a local HTTP server; they do not require browser downloads or Docker.
The opt-in live suite is documented in [docs/INSTALL.md](docs/INSTALL.md).
It calls each engine directly so a fallback cannot masquerade as that engine's
success. A missing runtime is a reported limitation, not a passing live probe.

`tests/scrape_goat/test_mcp_server.py::test_stdio_handshake_and_tools` launches
the actual stdio server in a subprocess, initializes an MCP session, lists
tools, and calls `version`, `engines`, and `scrape` against a local HTTP
fixture. It covers success, robots denial and invalid input without a browser
or Docker service. This checks the package transport, not harness registration.

## Local commands

| Task | Command |
|------|---------|
| Install (dev group) | `uv sync --group dev` |
| Quick scrape (network access) | `uv run scrape-goat scrape https://example.com --json` |
| Engine import report | `uv run scrape-goat engines --json` |
| Run tests | `uv run pytest` |
| Run quality gate | `uv run quality-gate/scripts/run-eval.py` |
| Build sdist + wheel | `uv build` |

## Share a proposed change

1. Contact the maintainer using [Support](SUPPORT.md) before substantial work.
   Describe the problem, scope, and proposed approach.
2. Keep the change focused and include a minimal reproduction or regression
   test where applicable.
3. Summarize the changes, compatibility impact, commands run, exit codes, and
   verification limits. The [contribution template](.github/PULL_REQUEST_TEMPLATE.md)
   can help organize this information even without a public repository.
4. Redact credentials, cookies, private URLs, and sensitive response data before
   sharing a patch or log.

Review, acceptance, response times, and release dates are not guaranteed.

## Commit messages

For versioned changes, use [Conventional Commits](https://www.conventionalcommits.org/):

```text
<type>(<scope>): <subject>

<body>
```

Types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `perf`, `build`,
`ci`. Scopes mirror module names (`router`, `cli`, `mcp`, `classifier`,
`engines`, `session`, `errors`, `parsers`).

## Publication status

No release is authorized by these instructions. The
[publish workflow](.github/workflows/publish.yml) is a template, not evidence of
a live repository, configured trusted publisher, or successful package release.
Repository creation, registry ownership, release authorization, and workflow
validation must be resolved before publication. Running `uv build` produces local
artifacts; it does not publish them. Passing local tests does not verify the
release workflow.

## Communication

- **Bug reports and feature requests:** follow [Support](SUPPORT.md).
- **Security issues:** use the private contact in [Security](SECURITY.md).
- **Conduct:** follow the [code of conduct](CODE_OF_CONDUCT.md).

## License

By contributing, you agree that your contributions are licensed under the
MIT License. See [LICENSE](LICENSE) for the full text. Dependencies and external
services retain their own licenses. In particular,
[ThePhaseless/Byparr](https://github.com/ThePhaseless/Byparr) is a separately
deployed GPL-3.0 sidecar, not MIT-licensed project code.
