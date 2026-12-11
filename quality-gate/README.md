# Quality gate

Run the harness from the repository root after installing the dev group:

```bash
uv sync --group dev
uv run quality-gate/scripts/run-eval.py
uv run quality-gate/scripts/run-eval.py --fast
uv run quality-gate/scripts/run-eval.py --json reports/eval.json
```

Use `uv run --no-sync python quality-gate/scripts/run-eval.py` in an already
prepared environment when a running Windows MCP process holds package
executables open. This does not install missing dependencies.

## Gates and actual defaults

| Gate | Definition | Blocking condition |
|------|------------|--------------------|
| lint | `eval/test_lint.py` | Ruff lint or formatting check exits nonzero for `src/` or `tests/` |
| typecheck | `eval/test_typecheck.py` | Mypy exits nonzero under the repository configuration |
| structure | `eval/test_structure.py` | Missing required directories, misplaced root Python files, duplicate directories, or a source module over 800 lines |
| coverage | `eval/test_coverage.py` | Tests fail, coverage report is missing, or statement coverage is below 50% |
| security | `eval/test_security.py` | Bandit cannot run or finds medium/high severity issues in `src/` |

The 800-line and 50% defaults are existing project thresholds, not claims that
the stricter 300-line/80% guidelines are met. The default suite includes local
HTTP fixtures and mocked browser/service adapters. Opt-in browser probes are
skipped unless `SCRAPE_GOAT_LIVE=1`; see [../docs/INSTALL.md](../docs/INSTALL.md).

## Source typing

```bash
uv run --no-sync python -m mypy src
```

The gate checks all source modules without `ignore_errors` or per-module error
suppression. `check_untyped_defs=true` also checks legacy unannotated bodies.
The engine registry uses a callable protocol and a typed result dictionary;
classifier signals, CLI options and inventories have explicit field types.
Optional imports are narrowed before use, parser attributes are checked as
strings, and MCP annotations use the SDK's `ToolAnnotations` model.

This is standard mypy checking, not a claim of strict or complete type safety.
Untyped third-party imports remain permitted by `ignore_missing_imports=true`.
Extensible cookie/JSON fields retain `Any`; casts are limited to normalized
Scrapling cookies and parsed Protego rules. Those SDK boundaries are also
covered by runtime tests. The default typecheck target is `src`, not tests.

## Overrides

Set environment variables using the syntax for the current shell:

| Variable | Default | Effect |
|----------|---------|--------|
| `EVAL_MIN_COVERAGE` | `50` | Minimum statement coverage percentage |
| `EVAL_MAX_MODULE_LINES` | `800` | Maximum source module lines |
| `EVAL_SKIP_SECURITY` | `false` | Explicitly skip Bandit when set to `true` |
| `EVAL_MYPY_STRICT` | `0` | Optional stricter audit: add `--strict` and include tests; not the default gate contract |
| `EVAL_RUFF_EXIT_ZERO` | unset | Legacy lint bypass; leave unset for verification |

`--fast` selects lint, typecheck and structure. `--skip security` omits that
gate. Report any omission alongside a result; do not call a partial run a
five-gate pass.

## Results

The report contains `gates`, `overall`, timing, selected mode, omitted gates, and per-gate subprocess
`exit_code`, stdout and stderr. A nonzero checker or test exit is a failure,
even if its output format changes or another test was skipped. An entirely
skipped gate is labeled `SKIP`, not `PASS`.

The harness exits 1 if any selected gate fails and 2 for an invalid invocation
location. It exits 0 when all selected gates pass or are explicitly skipped.
`overall` describes the selected gates only; `mode: full` requires all five
gates to have been selected. `complete` is true only when all five were selected
and each passed. Inspect the individual statuses to distinguish passes from
skips. Gate-regression
tests are in `tests/scrape_goat/test_quality_gate.py`.

The coverage gate has a 1,200-second outer allowance because it runs the
suite twice; other gates retain 180 seconds. A timeout is a failure with a
null `exit_code` and `timed_out: true`; later gates still run. The runner
keeps at most 256 KiB from the tail of each output stream and fails the gate
if output is truncated. `cleanup_uncertain: true` also makes a gate fail. A false value
means no cleanup error was detected, not that every descendant was verified.

On Windows the runner starts each gate through an isolated supervisor in a
kill-on-close Job Object. Job setup failure prevents that gate from starting.
On POSIX it requires `waitid` with `WNOWAIT`, starts a new session, and signals
the owned process group before reaping its leader. Platforms without those
POSIX primitives fail the gate before launch. Pipe draining and process waits
have separate bounded cleanup allowances; an output handle that remains open
is reported as uncertain. Processes that escape the job or group, work given
to external services, abrupt parent death and a stalled process creation are
outside these guarantees. The timeout is not a hard wall-clock deadline if
process creation itself stalls. The output limit applies to the outer runner;
the coverage gate's own test subprocesses separately capture their output.
