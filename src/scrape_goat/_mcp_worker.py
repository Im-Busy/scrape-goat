"""Owned subprocess boundary for explicitly bounded anonymous MCP fetches."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from scrape_goat._bounded_http import validate_limits
from scrape_goat._outcome import CleanupDiagnostic, outcome_fields

REQUEST_LIMIT = 64 * 1024
STDOUT_LIMIT = 4 * 1024 * 1024
STDERR_LIMIT = 64 * 1024
CLEANUP_SECONDS = 5.0
IO_CHUNK = 64 * 1024

_CHILD_BOOTSTRAP = r"""
import json, sys
request = json.loads(sys.stdin.buffer.read(65537))
from scrape_goat.cli import _result_to_dict, run
from scrape_goat.errors import ScrapeError
from scrape_goat.profiles import SessionInteractionRequired

try:
    result = _result_to_dict(run(
        request["url"],
        max_tier=request["max_tier"],
        cache_dir=request["cache_dir"],
        session="none",
        session_scope=None,
        require_auth=False,
        **request["options"],
    ).result)
except SessionInteractionRequired as exc:
    result = exc.as_dict()
except (ScrapeError, ValueError) as exc:
    result = {
        "ok": False,
        "error": {
            "type": type(exc).__name__,
            "url": request["url"],
            "tier": 0,
            "engine": "anonymous-http-worker",
            "message": getattr(exc, "message", str(exc)),
        },
    }
sys.stdout.write(json.dumps(result, separators=(",", ":")) + "\n")
sys.stdout.flush()
"""

_FORWARDED_ENV = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS",
)
_OPTION_KEYS = frozenset(
    {
        "tier",
        "force_fresh",
        "respect_robots",
        "respect_crawl_delay",
        "classifier_level",
        "timeout",
        "max_requests",
        "max_redirects",
        "max_retries",
    }
)


class WorkerError(RuntimeError):
    """A bounded worker failed without exposing its diagnostic stream."""


def _ordinary_cache_root(value: str | Path) -> Path:
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("cache_dir must be an absolute path")
    try:
        info = path.lstat()
    except OSError:
        raise ValueError("cache_dir must be an existing ordinary directory") from None
    if (
        not stat.S_ISDIR(info.st_mode)
        or path.is_symlink()
        or bool(getattr(info, "st_file_attributes", 0) & 0x400)
    ):
        raise ValueError("cache_dir must be an existing ordinary directory")
    return path


def _validate_request(
    url: str,
    max_tier: int,
    cache_dir: str | Path,
    request_timeout: int | float,
    options: dict[str, object],
) -> Path:
    if type(max_tier) is not int or max_tier not in (1, 2):
        raise ValueError("max_tier must be the integer 1 or 2")
    if type(request_timeout) not in (int, float) or not 0 < request_timeout <= 300:
        raise ValueError("request_timeout must be finite, positive and at most 300 seconds")
    parsed = urlparse(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(char.isspace() for char in url)
    ):
        raise ValueError("URL must be an absolute HTTP(S) URL without userinfo")
    _ = parsed.port
    if set(options) - _OPTION_KEYS:
        raise ValueError("Unsupported anonymous worker option")
    for name in ("tier", "classifier_level"):
        value = options.get(name)
        if value is not None and (type(value) is not int or not 1 <= value <= max_tier):
            raise ValueError(f"{name} must be an integer from 1 to max_tier")
    return _ordinary_cache_root(cache_dir)


def _child_environment(state_root: Path) -> dict[str, str]:
    environment = {key: os.environ[key] for key in _FORWARDED_ENV if key in os.environ}
    state = str(state_root)
    environment.update(
        {
            "HOME": state,
            "USERPROFILE": state,
            "LOCALAPPDATA": state,
            "APPDATA": state,
            "SCRAPE_GOAT_SESSION_DIR": str(state_root / "sessions"),
            "TEMP": state,
            "TMP": state,
            "TMPDIR": state,
            "UV_CACHE_DIR": state,
            "XDG_CACHE_HOME": state,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHON_DOTENV_DISABLED": "1",
            "SCRAPE_GOAT_LIVE": "0",
            "SCRAPE_GOAT_PROFILE_LOCAL_BROWSER": "0",
            "CLOAKBROWSER_AUTO_UPDATE": "false",
        }
    )
    return environment


async def _read_bounded(
    reader: asyncio.StreamReader,
    limit: int,
    overflow_event: asyncio.Event | None = None,
    frame: asyncio.Future[dict[str, Any]] | None = None,
) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    size = 0
    overflow = False
    while chunk := await reader.read(IO_CHUNK):
        remaining = limit - size
        if remaining > 0:
            chunks.append(chunk[:remaining])
            size += min(len(chunk), remaining)
        if len(chunk) > remaining:
            overflow = True
            if overflow_event is not None:
                overflow_event.set()
        if frame is not None and not frame.done() and not overflow and b"\n" in chunk:
            first = b"".join(chunks).split(b"\n", 1)[0]
            try:
                frame.set_result(_decode_result(first))
            except ValueError:
                pass
    return b"".join(chunks), overflow


async def _write_request(writer: asyncio.StreamWriter, payload: bytes) -> None:
    writer.write(payload)
    await writer.drain()
    writer.close()
    await writer.wait_closed()


async def _collect_io(
    stdout_task: asyncio.Task[Any],
    stderr_task: asyncio.Task[Any],
    stdin_task: asyncio.Task[None],
) -> tuple[Any, Any, None]:
    stdout, stderr, _ = await asyncio.gather(stdout_task, stderr_task, stdin_task)
    return stdout, stderr, None


async def _wait_task(task: asyncio.Task[Any], deadline: float) -> bool:
    while not task.done():
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return False
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=remaining)
        except asyncio.CancelledError:
            continue
        except TimeoutError:
            return False
        except Exception:
            return True
    return True


async def _cleanup_process(
    process: asyncio.subprocess.Process,
    readers: tuple[asyncio.Task[Any], ...],
    stdin_task: asyncio.Task[Any] | None = None,
    wait_task: asyncio.Task[int] | None = None,
) -> bool:
    deadline = asyncio.get_running_loop().time() + CLEANUP_SECONDS
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    if stdin_task is not None and not stdin_task.done():
        stdin_task.cancel()
    waiter = wait_task or asyncio.create_task(process.wait())
    tasks = (*readers, *((stdin_task,) if stdin_task is not None else ()), waiter)
    for task in tasks:
        if not await _wait_task(task, deadline):
            return False
        if task is not waiter:
            try:
                task.result()
            except (asyncio.CancelledError, OSError, BrokenPipeError):
                pass
            except Exception:
                return False
    return process.returncode is not None


async def _cleanup_launch(
    launch: asyncio.Task[asyncio.subprocess.Process],
) -> tuple[bool, int | None]:
    try:
        # Keep ownership through the spawn race. Returning while this task can
        # still create a child would leave no caller to terminate or reap it.
        process = await asyncio.shield(launch)
    except Exception:
        return True, None
    if process.stdout is None or process.stderr is None:
        if process.returncode is None:
            process.kill()
        try:
            await asyncio.wait_for(process.wait(), timeout=CLEANUP_SECONDS)
        except TimeoutError:
            return False, process.pid
        return process.returncode is not None, process.pid
    readers = (
        asyncio.create_task(_read_bounded(process.stdout, STDOUT_LIMIT)),
        asyncio.create_task(_read_bounded(process.stderr, STDERR_LIMIT)),
    )
    if process.stdin is not None:
        process.stdin.close()
    return await _cleanup_process(process, readers), process.pid


async def _settle_cleanup(task: asyncio.Task[Any]) -> tuple[Any, bool]:
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    return task.result(), cancelled


def _failure(url: str, kind: str, message: str, pid: int | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {
        "type": kind,
        "url": url,
        "tier": 0,
        "engine": "anonymous-http-worker",
        "message": message,
    }
    if pid is not None:
        error["worker_pid"] = pid
    return {"ok": False, "error": error, **outcome_fields(False)}


def _decode_result(data: bytes) -> dict[str, Any]:
    result = json.loads(data)
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        raise ValueError("worker returned an invalid result")
    if result["ok"] and (
        type(result.get("status_code")) is not int
        or not 200 <= result["status_code"] < 300
        or not isinstance(result.get("html"), str)
        or not result["html"]
    ):
        raise ValueError("worker returned invalid content")
    return result


async def run_anonymous_request(
    url: str,
    *,
    max_tier: int,
    cache_dir: str,
    request_timeout: int | float,
    options: dict[str, object],
) -> dict[str, Any]:
    """Run one bounded anonymous HTTP request in an owned Python process."""
    cache_root = _validate_request(url, max_tier, cache_dir, request_timeout, options)
    validate_limits(
        options.get("max_requests"), options.get("max_redirects"), options.get("max_retries")
    )
    worker_id = uuid4().hex
    state_root = cache_root / f"scrape-goat-request-{worker_id}"
    request = {
        "url": url,
        "max_tier": max_tier,
        "cache_dir": str(state_root),
        "options": options,
    }
    encoded = json.dumps(request, separators=(",", ":")).encode("utf-8")
    if len(encoded) > REQUEST_LIMIT:
        raise ValueError("anonymous worker request exceeds 64 KiB")
    try:
        state_root.mkdir(mode=0o700)
    except OSError:
        return _failure(url, "WorkerStateError", "task-owned worker state could not be created")
    started = asyncio.get_running_loop().time()
    deadline = started + float(request_timeout)
    launch = asyncio.create_task(
        asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-B",
            "-c",
            _CHILD_BOOTSTRAP,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=state_root,
            env=_child_environment(state_root),
            limit=IO_CHUNK,
        )
    )
    try:
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
        process = await asyncio.wait_for(asyncio.shield(launch), timeout=remaining)
    except TimeoutError:
        launch_cleanup = asyncio.create_task(_cleanup_launch(launch))
        (complete, pid), cancelled = await _settle_cleanup(launch_cleanup)
        if not complete:
            if cancelled:
                raise WorkerError(f"worker cleanup is uncertain; pid={pid or 'unknown'}") from None
            return _failure(
                url,
                "WorkerCleanupError",
                f"worker cleanup is uncertain; pid={pid or 'unknown'}",
                pid,
            )
        if cancelled:
            raise asyncio.CancelledError
        return _failure(url, "RequestTimeoutError", "request deadline expired")
    except asyncio.CancelledError:
        launch_cleanup = asyncio.create_task(_cleanup_launch(launch))
        (complete, pid), _ = await _settle_cleanup(launch_cleanup)
        if not complete:
            raise WorkerError(f"worker cleanup is uncertain; pid={pid or 'unknown'}") from None
        raise
    except (OSError, ValueError) as exc:
        return _failure(url, "WorkerStartError", f"worker could not start ({type(exc).__name__})")

    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    output_overflow = asyncio.Event()
    frame: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    stdout_task = asyncio.create_task(
        _read_bounded(process.stdout, STDOUT_LIMIT, output_overflow, frame)
    )
    stderr_task = asyncio.create_task(_read_bounded(process.stderr, STDERR_LIMIT, output_overflow))
    stdin_task = asyncio.create_task(_write_request(process.stdin, encoded))
    wait_task = asyncio.create_task(process.wait())
    io_task = asyncio.create_task(_collect_io(stdout_task, stderr_task, stdin_task))
    overflow_task = asyncio.create_task(output_overflow.wait())
    drain_tasks = (stdout_task, stderr_task, io_task)
    try:
        pending: set[asyncio.Future[Any]] = {wait_task, io_task, overflow_task, frame}
        while not (wait_task.done() and io_task.done()):
            remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            done, pending = await asyncio.wait(
                pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                raise TimeoutError
            if overflow_task in done:
                raise OverflowError
            for task in done:
                task.result()
            if frame in done:
                deadline = asyncio.get_running_loop().time() + CLEANUP_SECONDS
        if output_overflow.is_set():
            raise OverflowError
        stdout_result, stderr_result, _ = io_task.result()
        wait_task.result()
    except (TimeoutError, OverflowError) as exc:
        cleanup_task = asyncio.create_task(
            _cleanup_process(process, drain_tasks, stdin_task, wait_task)
        )
        complete, cancelled = await _settle_cleanup(cleanup_task)
        if cancelled:
            if not complete:
                raise WorkerError(f"worker cleanup is uncertain; pid={process.pid}") from None
            raise asyncio.CancelledError
        kind = "WorkerOutputLimitError" if isinstance(exc, OverflowError) else "RequestTimeoutError"
        message = (
            (
                "worker output exceeded its size limit"
                if isinstance(exc, OverflowError)
                else "request deadline expired"
            )
            if complete
            else f"worker cleanup is uncertain; pid={process.pid}"
        )
        if isinstance(exc, TimeoutError) and frame.done() and not output_overflow.is_set():
            result = frame.result()
            diagnostic = CleanupDiagnostic(
                worker_id, "anonymous-http-worker", "teardown", "cleanup_timeout", complete
            )
            return {**result, **outcome_fields(result["ok"], False, diagnostic)}
        result = _failure(url, kind, message, None if complete else process.pid)
        failure_diagnostic = (
            None
            if complete
            else CleanupDiagnostic(
                worker_id, "anonymous-http-worker", "teardown", "exit_unconfirmed", False
            )
        )
        return {**result, **outcome_fields(False, complete, failure_diagnostic)}
    except asyncio.CancelledError:
        cleanup_task = asyncio.create_task(
            _cleanup_process(process, drain_tasks, stdin_task, wait_task)
        )
        complete, _ = await _settle_cleanup(cleanup_task)
        if not complete:
            raise WorkerError(f"worker cleanup is uncertain; pid={process.pid}") from None
        raise
    except (OSError, RuntimeError):
        cleanup_task = asyncio.create_task(
            _cleanup_process(process, drain_tasks, stdin_task, wait_task)
        )
        complete, cancelled = await _settle_cleanup(cleanup_task)
        if cancelled:
            if not complete:
                raise WorkerError(f"worker cleanup is uncertain; pid={process.pid}") from None
            raise asyncio.CancelledError
        kind = "WorkerError" if complete else "WorkerCleanupError"
        message = (
            "worker protocol failed"
            if complete
            else f"worker cleanup is uncertain; pid={process.pid}"
        )
        return _failure(url, kind, message, None if complete else process.pid)
    finally:
        overflow_task.cancel()

    stdout, stdout_overflow = stdout_result
    _, stderr_overflow = stderr_result
    if not await _wait_task(wait_task, deadline):
        return _failure(
            url,
            "WorkerCleanupError",
            f"worker exit is uncertain; pid={process.pid}",
            process.pid,
        )
    if stdout_overflow or stderr_overflow:
        return _failure(url, "WorkerOutputLimitError", "worker output exceeded its size limit")
    if process.returncode != 0:
        if frame.done():
            result = frame.result()
            diagnostic = CleanupDiagnostic(
                worker_id, "anonymous-http-worker", "teardown", "worker_exit", True
            )
            return {**result, **outcome_fields(result["ok"], False, diagnostic)}
        return _failure(url, "WorkerExitError", "worker exited unsuccessfully")
    try:
        result = _decode_result(stdout)
    except ValueError:
        return _failure(url, "WorkerProtocolError", "worker returned malformed JSON")
    return {**result, **outcome_fields(result["ok"], True)}
