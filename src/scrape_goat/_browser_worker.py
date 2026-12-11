"""Run one browser fetch in a process with a separate cleanup allowance."""

from __future__ import annotations

import json
import os
import queue
import signal
import struct
import subprocess
import sys
import threading
from contextlib import redirect_stdout
from dataclasses import dataclass
from typing import IO, Any
from uuid import uuid4

from scrape_goat._outcome import CleanupDiagnostic, cleanup_failed, publish, publisher

FRAME_LIMIT = 8 * 1024 * 1024
CLEANUP_SECONDS = 5.0
_ARGV = [
    sys.executable,
    "-I",
    "-B",
    "-c",
    "from scrape_goat._browser_worker import child_main; child_main()",
]
_killpg = getattr(os, "killpg", None)
BROWSER_ENGINES = frozenset({"scrapling", "seleniumbase", "cloakbrowser"})


@dataclass(frozen=True)
class BrowserOutcome:
    payload: dict[str, Any]
    cleanup_confirmed: bool | None
    cleanup_diagnostic: CleanupDiagnostic | None = None


def _encode(value: object) -> bytes:
    data = json.dumps(value, separators=(",", ":")).encode("utf-8")
    if len(data) > FRAME_LIMIT:
        raise ValueError("worker frame exceeds its size limit")
    return struct.pack("!I", len(data)) + data


def _read(stream: IO[bytes]) -> dict[str, Any]:
    header = stream.read(4)
    if len(header) != 4:
        raise ValueError("worker frame is missing")
    (size,) = struct.unpack("!I", header)
    if not 0 < size <= FRAME_LIMIT:
        raise ValueError("worker frame exceeds its size limit")
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("worker frame is incomplete")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("invalid worker frame")
    return result


def _read_outcome(stream: IO[bytes], results: queue.Queue[dict[str, Any] | None]) -> None:
    try:
        result = _read(stream)
        has_result = isinstance(result.get("result"), dict)
        has_error = isinstance(result.get("error"), dict)
        results.put(result if has_result != has_error else None)
    except (OSError, ValueError):
        results.put(None)
    # Drain until exit so subsequent output cannot block teardown.
    try:
        while stream.read(64 * 1024):
            pass
    except OSError:
        pass
    finally:
        stream.close()


def _write_request(stream: IO[bytes], data: bytes) -> None:
    try:
        with stream:
            stream.write(data)
    except OSError:
        pass


class _ProcessTree:
    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.process = process
        self.job: Any = None
        if os.name == "nt":
            import win32api
            import win32job

            job = win32job.CreateJobObject(None, "")
            try:
                settings = win32job.QueryInformationJobObject(
                    job, win32job.JobObjectExtendedLimitInformation
                )
                settings["BasicLimitInformation"]["LimitFlags"] |= (
                    win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                )
                win32job.SetInformationJobObject(
                    job, win32job.JobObjectExtendedLimitInformation, settings
                )
                handle = win32api.OpenProcess(0x0101, False, process.pid)
                try:
                    win32job.AssignProcessToJobObject(job, handle)
                finally:
                    handle.Close()
            except BaseException:
                job.Close()
                raise
            self.job = job

    def empty(self) -> bool:
        if self.job is not None:
            import win32job

            accounting = win32job.QueryInformationJobObject(
                self.job, win32job.JobObjectBasicAccountingInformation
            )
            return accounting["ActiveProcesses"] == 0
        try:
            if _killpg is None:
                return False
            _killpg(self.process.pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            return False
        return False

    def stop(self) -> None:
        if self.job is not None:
            import win32job

            win32job.TerminateJobObject(self.job, 1)
        elif self.process.poll() is None and _killpg is not None:
            try:
                _killpg(self.process.pid, getattr(signal, "SIGKILL", 9))
            except ProcessLookupError:
                pass

    def close(self) -> None:
        if self.job is not None:
            self.job.Close()


def run_browser(engine: str, options: dict[str, Any], timeout: float) -> BrowserOutcome:
    """Run an allowlisted worker and qualify its outcome after teardown."""
    worker_id = uuid4().hex
    failed = {
        "error": {"type": "NetworkError", "message": "Browser worker did not return a result"}
    }
    try:
        request = _encode({"engine": engine, "options": options})
        process = subprocess.Popen(  # nosec B603
            list(_ARGV),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=os.name != "nt",
        )
    except (OSError, ValueError):
        return BrowserOutcome(failed, None)
    assert process.stdin is not None and process.stdout is not None
    try:
        tree = _ProcessTree(process)
    except Exception:
        process.kill()
        try:
            process.wait(timeout=CLEANUP_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        process.stdin.close()
        process.stdout.close()
        observed = process.returncode is not None
        return BrowserOutcome(
            failed,
            False,
            CleanupDiagnostic(worker_id, engine, "startup", "isolation_failed", observed),
        )
    results: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=1)
    reader = threading.Thread(target=_read_outcome, args=(process.stdout, results), daemon=True)
    writer = threading.Thread(target=_write_request, args=(process.stdin, request), daemon=True)
    reader.start()
    writer.start()
    code = "worker_exit"
    payload = None
    try:
        try:
            payload = results.get(timeout=timeout)
        except queue.Empty:
            code = "fetch_timeout"
        if code != "fetch_timeout":
            try:
                status = process.wait(timeout=CLEANUP_SECONDS)
                if status == 0 and tree.empty():
                    return BrowserOutcome(payload or failed, True)
                code = "close_failed" if status == 3 else "worker_exit"
                if status == 0:
                    code = "descendants_remaining"
            except subprocess.TimeoutExpired:
                code = "cleanup_timeout"
    finally:
        try:
            if not tree.empty():
                tree.stop()
            process.wait(timeout=CLEANUP_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            tree.close()
    return BrowserOutcome(
        payload or failed,
        False,
        CleanupDiagnostic(worker_id, engine, "teardown", code, process.returncode is not None),
    )


def engine_error(error: Any) -> dict[str, Any]:
    """Keep the fetch error type and status, with a controlled message."""
    return {
        "type": type(error).__name__,
        "message": "Browser fetch failed",
        **{
            key: getattr(error, key)
            for key in ("status_code", "retry_after", "block_type")
            if getattr(error, key, None) is not None
        },
    }


def restore_engine_error(url: str, tier: int, engine: str, error: dict[str, Any]) -> Any:
    from scrape_goat import errors

    args = (url, tier, engine, "Browser fetch failed")
    kind = str(error.get("type", ""))
    status = error.get("status_code", 0)
    if kind == "HttpError":
        return errors.HttpError(*args, status)
    if kind == "RateLimitError":
        return errors.RateLimitError(*args, status, error.get("retry_after"))
    if kind == "BlockedError":
        return errors.BlockedError(*args, status, error.get("block_type"))
    error_type = {
        "EngineNotAvailableError": errors.EngineNotAvailableError,
        "JsRequiredError": errors.JsRequiredError,
        "ProxyError": errors.ProxyError,
    }.get(kind, errors.NetworkError)
    return error_type(*args)


def child_main() -> None:
    """Read a request, publish its outcome, and exit with the cleanup status."""
    from scrape_goat import engines
    from scrape_goat.errors import ScrapeError
    from scrape_goat.profiles import SessionInteractionRequired

    protocol = sys.stdout.buffer
    sent = False

    def send(message: dict[str, Any]) -> None:
        nonlocal sent
        if not sent:
            data = _encode(message)
            protocol.write(data)
            protocol.flush()
            sent = True

    publisher.set(send)
    try:
        with redirect_stdout(sys.stderr):
            request = _read(sys.stdin.buffer)
            engine = request["engine"]
            options = request["options"]
            result: dict[str, Any]
            if engine in BROWSER_ENGINES:
                result = dict(dict(engines.ENGINES)[engine](**options))
            elif engine == "session-playwright":
                from scrape_goat.profile_browser import _fetch_profile_page

                result = _fetch_profile_page(**options)
            elif engine == "workflow-playwright":
                from scrape_goat.workflow import _fetch_playwright_page

                result = _fetch_playwright_page(**options)
            else:
                raise ValueError("Unknown browser worker")
            publish({"result": result})
    except ScrapeError as exc:
        publish({"error": engine_error(exc)})
    except SessionInteractionRequired as exc:
        publish({"error": {"reason": exc.reason, "message": str(exc)}})
    except Exception:
        publish({"error": {"type": "NetworkError", "message": "Browser worker failed"}})
    raise SystemExit(3 if cleanup_failed.get() else 0)
