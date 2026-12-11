"""Quality-gate evaluation orchestrator.

Runs all gate tests and produces a structured JSON report. Designed to be
invoked by agents or CI pipelines as a single quality checkpoint.

Usage:
    uv run quality-gate/scripts/run-eval.py                  # All gates
    uv run quality-gate/scripts/run-eval.py --fast            # Quick checks
    uv run quality-gate/scripts/run-eval.py --json report.json # Output to file
    uv run quality-gate/scripts/run-eval.py --skip security   # Skip a gate
"""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

GATE_ORDER = ["lint", "typecheck", "structure", "coverage", "security"]

GATE_FILES = {
    "lint": "test_lint.py",
    "typecheck": "test_typecheck.py",
    "structure": "test_structure.py",
    "coverage": "test_coverage.py",
    "security": "test_security.py",
}

FAST_GATES = {"lint", "typecheck", "structure"}
DEFAULT_GATE_TIMEOUT_SECONDS = 180
GATE_TIMEOUT_SECONDS = {"coverage": 1200}
CLEANUP_TIMEOUT_SECONDS = 5
OUTPUT_LIMIT_BYTES = 256 * 1024
WINDOWS_JOB_BOOTSTRAP = (
    "import runpy,sys; "
    "runner=runpy.run_path(sys.argv[1]); "
    "sys.exit(runner['_run_in_windows_job'](sys.argv[2:]))"
)


def _run_in_windows_job(command: list[str]) -> int:
    """Start a child only after this supervisor has joined a kill-on-close job."""
    import ctypes
    from ctypes import wintypes

    class BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IOCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_uint64)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimitInformation),
            ("IoInfo", IOCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        limits = ExtendedLimitInformation()
        limits.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())
    except BaseException:
        kernel32.CloseHandle(job)
        raise
    # Process exit closes the non-inheritable handle, including on forced exit.
    return subprocess.call(command)


class _TailCapture:
    """Drain a pipe while retaining only a bounded tail for the report."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.truncated = False
        self.error = ""
        self.lock = threading.Lock()

    def read(self, stream) -> None:
        try:
            while chunk := stream.read(8192):
                with self.lock:
                    self.data.extend(chunk)
                    if len(self.data) > OUTPUT_LIMIT_BYTES:
                        del self.data[:-OUTPUT_LIMIT_BYTES]
                        self.truncated = True
        except (OSError, ValueError) as exc:
            with self.lock:
                self.error = str(exc)
        finally:
            stream.close()

    def snapshot(self) -> tuple[str, str, bool]:
        with self.lock:
            text = bytes(self.data).decode("utf-8", errors="replace").strip()
            if self.truncated:
                text = "[earlier output truncated]\n" + text
            return text, self.error, self.truncated


def _finish_readers(readers: list[threading.Thread], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    for reader in readers:
        reader.join(max(0.0, deadline - time.monotonic()))
    return all(not reader.is_alive() for reader in readers)


def _wait_posix(process: subprocess.Popen, timeout: float) -> tuple[bool, str]:
    """Observe exit without reaping, then signal the owned group before wait()."""
    deadline = time.monotonic() + timeout
    timed_out = False
    error = ""
    try:
        while True:
            observed = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if observed is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            time.sleep(min(0.05, remaining))
    except (OSError, ChildProcessError) as exc:
        return False, f"Could not observe the gate process; group identity is uncertain: {exc}"
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as exc:
        error = f"{error} Could not signal the gate process group: {exc}".strip()
        try:
            process.kill()
        except OSError:
            pass
    return timed_out, error


def _run_owned(command: list[str], project_root: Path, timeout: float) -> dict:
    """Run a gate with bounded output and best-effort owned-process cleanup."""
    windows = sys.platform == "win32"
    if not windows and not all(
        hasattr(os, name) for name in ("waitid", "P_PID", "WEXITED", "WNOHANG", "WNOWAIT", "killpg")
    ):
        return {
            "exit_code": None, "stdout": "", "stderr": "Required POSIX process-group support is unavailable.",
            "timed_out": False, "cleanup_uncertain": True, "output_truncated": False,
            "duration_seconds": 0.0,
        }
    if windows:
        command = [
            command[0], "-I", "-S", "-B", "-c", WINDOWS_JOB_BOOTSTRAP,
            str(Path(__file__).resolve()), *command,
        ]

    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command, cwd=str(project_root), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=not windows, bufsize=0,
        )
    except OSError as exc:
        return {
            "exit_code": None, "stdout": "", "stderr": f"Could not start gate: {exc}",
            "timed_out": False, "cleanup_uncertain": False, "output_truncated": False,
            "duration_seconds": round(time.monotonic() - started, 2),
        }

    captures = [_TailCapture(), _TailCapture()]
    readers = [
        threading.Thread(target=capture.read, args=(stream,), daemon=True)
        for capture, stream in zip(captures, (process.stdout, process.stderr), strict=True)
    ]
    for reader in readers:
        reader.start()

    timed_out = False
    cleanup_error = ""
    remaining = max(0.0, timeout - (time.monotonic() - started))
    try:
        if windows:
            try:
                process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    process.kill()
                except OSError as exc:
                    cleanup_error = f"Could not terminate the job supervisor: {exc}"
        else:
            timed_out, cleanup_error = _wait_posix(process, remaining)
        try:
            process.wait(timeout=CLEANUP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            cleanup_error = f"{cleanup_error} Gate process did not exit within cleanup budget.".strip()
    except BaseException:
        try:
            if windows:
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=CLEANUP_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            pass
        raise

    readers_done = _finish_readers(readers, CLEANUP_TIMEOUT_SECONDS)
    stdout, stdout_error, stdout_truncated = captures[0].snapshot()
    stderr, stderr_error, stderr_truncated = captures[1].snapshot()
    if not readers_done:
        cleanup_error = f"{cleanup_error} Output handles remained open after cleanup.".strip()
    if stdout_error or stderr_error:
        cleanup_error = f"{cleanup_error} Output collection failed: {stdout_error} {stderr_error}".strip()
    diagnostics = []
    if timed_out:
        diagnostics.append(f"Timed out after {timeout:g} seconds.")
    if cleanup_error:
        diagnostics.append(cleanup_error)
    if stdout_truncated or stderr_truncated:
        diagnostics.append("Gate output was truncated.")
    stderr = "\n".join([*diagnostics, stderr]).strip()
    return {
        "exit_code": None if timed_out else process.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "timed_out": timed_out,
        "cleanup_uncertain": bool(cleanup_error),
        "output_truncated": stdout_truncated or stderr_truncated,
        "duration_seconds": round(time.monotonic() - started, 2),
    }


def run_gate(project_root: Path, gate_name: str) -> dict:
    """Run a single gate test and return its result.

    Uses the project's venv Python directly rather than ``uv run`` because
    the uv trampoline on Windows fails when the script path is deep (the
    ``error: uv trampoline failed to canonicalize script path`` issue we
    hit during the 2026-09-10 customer stress test). Falling back to the
    venv Python is portable across Windows / Linux / macOS and matches
    how ``uv run`` itself resolves commands.
    """
    test_file = GATE_FILES[gate_name]
    test_path = project_root / "quality-gate" / "eval" / test_file
    eval_dir = project_root / "quality-gate" / "eval"

    # Resolve the venv Python path. ``.venv/Scripts/python.exe`` on Windows,
    # ``.venv/bin/python`` elsewhere. Falls back to ``sys.executable`` if
    # the venv cannot be located (e.g. running outside the project tree).
    if sys.platform == "win32":
        venv_python = project_root / ".venv" / "Scripts" / "python.exe"
    else:
        venv_python = project_root / ".venv" / "bin" / "python"
    python_exe = str(venv_python) if venv_python.exists() else sys.executable

    timeout = GATE_TIMEOUT_SECONDS.get(gate_name, DEFAULT_GATE_TIMEOUT_SECONDS)
    result = _run_owned(
        [
            python_exe, "-m", "pytest", str(test_path), "-q", "-rA",
            "--no-header", "--tb=short", f"--rootdir={eval_dir}",
        ],
        project_root,
        timeout,
    )
    passed = (
        result["exit_code"] == 0
        and not result["cleanup_uncertain"]
        and not result["output_truncated"]
    )
    output = result["stdout"]
    has_pass = bool(re.search(r"\b\d+ passed\b|^PASSED\b", output, re.IGNORECASE | re.MULTILINE))
    has_skip = bool(re.search(r"\b\d+ skipped\b|^SKIPPED\b", output, re.IGNORECASE | re.MULTILINE))
    skipped = passed and not has_pass and has_skip
    if passed and not (has_pass or has_skip):
        passed = False
        result["stderr"] = f"Could not identify pytest outcomes.\n{result['stderr']}".strip()

    return {
        "status": "SKIP" if skipped else "PASS" if passed else "FAIL",
        "exit_code": result["exit_code"],
        "duration_seconds": result["duration_seconds"],
        "stdout": result["stdout"],
        "stderr": result["stderr"][:500],
        "timed_out": result["timed_out"],
        "cleanup_uncertain": result["cleanup_uncertain"],
        "output_truncated": result["output_truncated"],
    }


def run_all_gates(project_root: Path, skip_gates: set[str], fast: bool) -> list[dict]:
    """Run all configured gates and return results list."""
    results = []
    gates_to_run = set(FAST_GATES) if fast else set(GATE_ORDER)
    gates_to_run -= skip_gates

    ordered = [g for g in GATE_ORDER if g in gates_to_run]

    print(f"Running {len(ordered)} gate(s)...")
    print()

    for gate_name in ordered:
        label = f"[{gate_name}]"
        print(f"{label:<14}", end="", flush=True)
        result = run_gate(project_root, gate_name)
        result["gate"] = gate_name
        results.append(result)

        icon = "PASS" if result["status"] == "PASS" else "SKIP" if result["status"] == "SKIP" else "FAIL"
        print(f"{icon} ({result['duration_seconds']:.1f}s)")

        if result["status"] == "FAIL":
            for line in (result["stderr"] or result["stdout"]).splitlines()[-5:]:
                print(f"              {line}")

    return results


def build_report(project_name: str, results: list[dict]) -> dict:
    """Build the structured JSON report from gate results."""
    gates = {r["gate"]: {k: v for k, v in r.items() if k != "gate"} for r in results}
    overall = "PASS" if all(r["status"] in ("PASS", "SKIP") for r in results) else "FAIL"
    selected = set(gates)
    mode = "full" if selected == set(GATE_ORDER) else "fast" if selected == FAST_GATES else "partial"

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "project": project_name,
        "gates": gates,
        "overall": overall,
        "total_duration_seconds": round(sum(r["duration_seconds"] for r in results), 2),
        "mode": mode,
        "omitted_gates": [gate for gate in GATE_ORDER if gate not in selected],
        "complete": selected == set(GATE_ORDER) and all(r["status"] == "PASS" for r in results),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run project quality gates")
    parser.add_argument("--fast", action="store_true", help="Only lint + typecheck + structure (skip coverage, security)")
    parser.add_argument("--skip", nargs="+", choices=GATE_ORDER, default=[], help="Gates to skip")
    parser.add_argument("--json", type=Path, help="Path to write JSON report")
    args = parser.parse_args()

    project_root = Path.cwd()
    if not (project_root / "pyproject.toml").exists():
        print("ERROR: Must be run from project root (where pyproject.toml lives)")
        sys.exit(2)

    project_name = project_root.name
    skip_set = set(args.skip)
    results = run_all_gates(project_root, skip_set, args.fast)
    report = build_report(project_name, results)

    print()
    print(
        f"Selected gates: {report['overall']} ({report['mode']}; "
        f"{report['total_duration_seconds']:.1f}s total)"
    )

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2, ensure_ascii=False))
        print(f"Report written to: {args.json}")

    failed = [r for r in results if r["status"] == "FAIL"]
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
