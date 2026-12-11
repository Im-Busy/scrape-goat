"""The gate must fail closed when a checker fails or cannot run."""

import importlib.util
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_gate(relative):
    spec = importlib.util.spec_from_file_location("gate", ROOT / "quality-gate" / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "file,function",
    [
        ("test_lint.py", "test_ruff_format"),
        ("test_security.py", "test_bandit_scan"),
    ],
)
def test_checker_failure_is_not_success(file, function):
    module = load_gate("eval/" + file)
    with patch.object(
        module.subprocess,
        "run",
        return_value=SimpleNamespace(
            returncode=1, stdout="", stderr="missing tool or new output format"
        ),
    ):
        with pytest.raises(AssertionError):
            getattr(module, function)(ROOT, {"skip_security": False})


def owned_result(**overrides):
    result = {
        "exit_code": 0,
        "stdout": "1 passed",
        "stderr": "",
        "timed_out": False,
        "cleanup_uncertain": False,
        "output_truncated": False,
        "duration_seconds": 0.1,
    }
    result.update(overrides)
    return result


def test_gate_failure_with_skips_is_still_failure():
    module = load_gate("scripts/run-eval.py")
    with patch.object(
        module, "_run_owned", return_value=owned_result(exit_code=1, stdout="1 failed, 1 skipped")
    ):
        assert module.run_gate(ROOT, "lint")["status"] == "FAIL"


def test_skipped_gate_is_reported_as_skipped():
    module = load_gate("scripts/run-eval.py")
    with patch.object(module, "_run_owned", return_value=owned_result(stdout="1 skipped")):
        assert module.run_gate(ROOT, "security")["status"] == "SKIP"


def test_quiet_pytest_skip_is_reported_as_skipped():
    module = load_gate("scripts/run-eval.py")
    output = "s [100%]\nSKIPPED [1] test_security.py: scan disabled"
    with patch.object(module, "_run_owned", return_value=owned_result(stdout=output)) as run:
        assert module.run_gate(ROOT, "security")["status"] == "SKIP"
    assert "-rA" in run.call_args.args[0]


def test_unrecognized_success_output_does_not_pass_the_gate():
    module = load_gate("scripts/run-eval.py")
    with patch.object(module, "_run_owned", return_value=owned_result(stdout="unrecognized")):
        result = module.run_gate(ROOT, "lint")
    assert result["status"] == "FAIL"
    assert "Could not identify pytest outcomes" in result["stderr"]


@pytest.mark.parametrize(
    ("gate", "expected_timeout"),
    [("lint", 180), ("typecheck", 180), ("structure", 180), ("coverage", 1200), ("security", 180)],
)
def test_gate_timeouts_keep_coverage_and_other_budgets(gate, expected_timeout):
    module = load_gate("scripts/run-eval.py")
    with patch.object(module, "_run_owned", return_value=owned_result()) as run:
        assert module.run_gate(ROOT, gate)["status"] == "PASS"
    assert run.call_args.args[2] == expected_timeout


def test_timeout_report_is_serializable_and_security_still_runs(tmp_path, monkeypatch, capsys):
    module = load_gate("scripts/run-eval.py")
    calls = []

    def run(command, project_root, timeout):
        gate = next(Path(arg).name for arg in command if Path(arg).name.startswith("test_"))
        calls.append(gate)
        if gate == "test_coverage.py":
            return owned_result(
                exit_code=None,
                stdout="partial output",
                stderr="Timed out after 1200 seconds.",
                timed_out=True,
            )
        return owned_result()

    report_path = tmp_path / "report.json"
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(module.sys, "argv", ["run-eval.py", "--json", str(report_path)])
    monkeypatch.setattr(module, "_run_owned", run)
    with pytest.raises(SystemExit) as exc:
        module.main()
    report = json.loads(report_path.read_text())
    assert exc.value.code == 1
    assert calls == [
        "test_lint.py",
        "test_typecheck.py",
        "test_structure.py",
        "test_coverage.py",
        "test_security.py",
    ]
    assert report["overall"] == "FAIL"
    assert report["gates"]["coverage"]["exit_code"] is None
    assert report["gates"]["coverage"]["timed_out"] is True
    assert report["gates"]["security"]["status"] == "PASS"
    assert "Timed out after 1200 seconds." in capsys.readouterr().out


def test_partial_selection_is_not_labeled_as_a_full_gate():
    module = load_gate("scripts/run-eval.py")
    result = {"gate": "lint", "status": "PASS", "duration_seconds": 0.1}
    report = module.build_report("scrape-goat", [result])
    assert report["mode"] == "partial"
    assert report["omitted_gates"] == ["typecheck", "structure", "coverage", "security"]
    assert report["complete"] is False


def test_uncertain_cleanup_fails_an_otherwise_successful_gate():
    module = load_gate("scripts/run-eval.py")
    with patch.object(module, "_run_owned", return_value=owned_result(cleanup_uncertain=True)):
        assert module.run_gate(ROOT, "lint")["status"] == "FAIL"


def test_truncated_output_fails_an_otherwise_successful_gate():
    module = load_gate("scripts/run-eval.py")
    with patch.object(module, "_run_owned", return_value=owned_result(output_truncated=True)):
        assert module.run_gate(ROOT, "lint")["status"] == "FAIL"


def test_output_capture_is_bounded_and_marks_truncation():
    module = load_gate("scripts/run-eval.py")
    capture = module._TailCapture()
    capture.read(io.BytesIO(b"x" * module.OUTPUT_LIMIT_BYTES + b"final"))
    text, error, truncated = capture.snapshot()
    assert text.startswith("[earlier output truncated]")
    assert text.endswith("final")
    assert len(capture.data) == module.OUTPUT_LIMIT_BYTES
    assert error == ""
    assert truncated is True


def test_reader_wait_is_bounded_when_a_handle_stays_open():
    module = load_gate("scripts/run-eval.py")
    release = threading.Event()
    reader = threading.Thread(target=release.wait, daemon=True)
    reader.start()
    try:
        assert module._finish_readers([reader], 0.01) is False
    finally:
        release.set()
        reader.join(timeout=2)
    assert not reader.is_alive()


def test_supervisor_flag_is_not_a_runner_entrypoint(tmp_path):
    runner = ROOT / "quality-gate" / "scripts" / "run-eval.py"
    marker = tmp_path / "bypass"
    child_code = f"from pathlib import Path; Path({str(marker)!r}).write_text('executed')"
    result = subprocess.run(
        [sys.executable, str(runner), "--_windows-job", sys.executable, "-c", child_code],
        cwd=ROOT,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 2
    assert not marker.exists()


def test_coverage_gate_keeps_both_distinct_suite_runs(tmp_path, monkeypatch):
    module = load_gate("eval/test_coverage.py")
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        for arg in command:
            if arg.startswith("--cov-report=json:"):
                Path(arg.removeprefix("--cov-report=json:")).write_text(
                    json.dumps({"totals": {"percent_covered": 50}})
                )
        return SimpleNamespace(returncode=0, stdout="1 passed", stderr="")

    monkeypatch.setattr(module.subprocess, "run", run)
    module.test_coverage_threshold(ROOT, {"min_coverage": 50}, tmp_path)
    module.test_all_tests_pass_without_coverage(ROOT)
    assert len(commands) == 2
    assert "--cov=src" in commands[0]
    assert "--cov=src" not in commands[1]
    assert str(ROOT / "tests") in commands[0]
    assert str(ROOT / "tests") in commands[1]


def test_posix_group_is_signaled_before_the_leader_is_reaped(monkeypatch):
    module = load_gate("scripts/run-eval.py")
    calls = []
    process = SimpleNamespace(pid=12345)
    for name in ("P_PID", "WEXITED", "WNOHANG", "WNOWAIT"):
        monkeypatch.setattr(module.os, name, getattr(module.os, name, 1), raising=False)
    monkeypatch.setattr(
        module.signal, "SIGKILL", getattr(module.signal, "SIGKILL", 9), raising=False
    )
    monkeypatch.setattr(
        module.os, "waitid", lambda *args: calls.append("observe") or object(), raising=False
    )
    monkeypatch.setattr(module.os, "killpg", lambda *args: calls.append("signal"), raising=False)
    assert module._wait_posix(process, 1) == (False, "")
    assert calls == ["observe", "signal"]


def test_posix_does_not_signal_when_group_identity_is_uncertain(monkeypatch):
    module = load_gate("scripts/run-eval.py")
    process = SimpleNamespace(pid=12345)
    for name in ("P_PID", "WEXITED", "WNOHANG", "WNOWAIT"):
        monkeypatch.setattr(module.os, name, getattr(module.os, name, 1), raising=False)
    signal_group = Mock()
    monkeypatch.setattr(module.os, "killpg", signal_group, raising=False)
    monkeypatch.setattr(
        module.os, "waitid", Mock(side_effect=ChildProcessError("already reaped")), raising=False
    )
    timed_out, error = module._wait_posix(process, 1)
    assert timed_out is False
    assert "group identity is uncertain" in error
    signal_group.assert_not_called()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Objects are Windows-only")
def test_windows_job_setup_failure_does_not_start_child(monkeypatch):
    import ctypes

    module = load_gate("scripts/run-eval.py")
    kernel32 = SimpleNamespace(
        CreateJobObjectW=Mock(return_value=1),
        SetInformationJobObject=Mock(return_value=True),
        AssignProcessToJobObject=Mock(return_value=False),
        GetCurrentProcess=Mock(return_value=1),
        CloseHandle=Mock(return_value=True),
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: kernel32)
    with patch.object(module.subprocess, "call") as child, pytest.raises(OSError):
        module._run_in_windows_job(["must-not-start"])
    child.assert_not_called()
    kernel32.CloseHandle.assert_called_once_with(1)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Objects are Windows-only")
@pytest.mark.parametrize("exit_code", [0, 7])
def test_windows_fixed_bootstrap_propagates_child_exit(exit_code):
    module = load_gate("scripts/run-eval.py")
    runner = ROOT / "quality-gate" / "scripts" / "run-eval.py"
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            module.WINDOWS_JOB_BOOTSTRAP,
            str(runner),
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            f"raise SystemExit({exit_code})",
        ],
        cwd=ROOT,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == exit_code, result.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Objects are Windows-only")
@pytest.mark.parametrize("mode", ["timeout", "normal"])
def test_windows_job_terminates_owned_child_and_grandchild(tmp_path, mode):
    import ctypes
    from ctypes import wintypes

    module = load_gate("scripts/run-eval.py")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    ready = tmp_path / "ready.json"
    release = tmp_path / "release"
    leaf_code = "import time; time.sleep(30)"
    child_code = (
        "import json, os, pathlib, subprocess, sys, time; "
        f"child = subprocess.Popen([sys.executable, '-I', '-S', '-B', '-c', {leaf_code!r}]); "
        f"pathlib.Path({str(ready)!r}).write_text(json.dumps([os.getpid(), child.pid])); "
        "print('ready', flush=True)\n"
    )
    if mode == "timeout":
        child_code += "time.sleep(30)"
    else:
        child_code += f"while not pathlib.Path({str(release)!r}).exists():\n    time.sleep(0.02)"
    results = queue.Queue()
    worker = threading.Thread(
        target=lambda: results.put(
            module._run_owned([sys.executable, "-I", "-S", "-B", "-c", child_code], ROOT, 5)
        ),
        daemon=True,
    )
    handles = []
    worker.start()
    try:
        deadline = time.monotonic() + 4
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        pids = json.loads(ready.read_text())
        for pid in pids:
            handle = kernel32.OpenProcess(0x00100001, False, pid)
            assert handle, ctypes.WinError(ctypes.get_last_error())
            handles.append(handle)
        if mode == "normal":
            release.write_text("continue")
        result = results.get(timeout=12)
        assert result["timed_out"] is (mode == "timeout")
        assert result["exit_code"] == (None if mode == "timeout" else 0)
        assert "ready" in result["stdout"]
        assert result["cleanup_uncertain"] is False
        for handle in handles:
            assert kernel32.WaitForSingleObject(handle, 2000) == 0
    finally:
        for handle in handles:
            if kernel32.WaitForSingleObject(handle, 0) != 0:
                kernel32.TerminateProcess(handle, 1)
            kernel32.CloseHandle(handle)
        worker.join(timeout=12)
    assert not worker.is_alive()


@pytest.mark.skipif(
    os.name != "posix" or not hasattr(os, "pidfd_open"),
    reason="This process-identity check requires Linux pidfds",
)
def test_posix_timeout_terminates_owned_child_and_grandchild(tmp_path):
    import select

    module = load_gate("scripts/run-eval.py")
    ready = tmp_path / "ready.json"
    leaf_code = "import time; time.sleep(30)"
    child_code = (
        "import json, os, pathlib, subprocess, sys, time; "
        f"child = subprocess.Popen([sys.executable, '-I', '-S', '-B', '-c', {leaf_code!r}]); "
        f"pathlib.Path({str(ready)!r}).write_text(json.dumps([os.getpid(), child.pid])); "
        "print('ready', flush=True); time.sleep(30)"
    )
    results = queue.Queue()
    worker = threading.Thread(
        target=lambda: results.put(
            module._run_owned([sys.executable, "-I", "-S", "-B", "-c", child_code], ROOT, 5)
        ),
        daemon=True,
    )
    handles = []
    worker.start()
    try:
        deadline = time.monotonic() + 4
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        handles = [os.pidfd_open(pid) for pid in json.loads(ready.read_text())]
        result = results.get(timeout=12)
        assert result["timed_out"] is True
        assert result["cleanup_uncertain"] is False
        for handle in handles:
            poller = select.poll()
            poller.register(handle, select.POLLIN)
            assert poller.poll(2000)
    finally:
        for handle in handles:
            os.close(handle)
        worker.join(timeout=12)
    assert not worker.is_alive()
