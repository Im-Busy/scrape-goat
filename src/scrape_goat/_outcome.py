"""Public cleanup metadata and the private fetch-to-worker publishing hook."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class CleanupDiagnostic:
    """Allowlisted cleanup information for one request-owned worker."""

    worker_id: str
    engine: str
    phase: str
    code: str
    exit_observed: bool


def outcome_fields(
    content_valid: bool,
    confirmed: bool | None = None,
    diagnostic: CleanupDiagnostic | None = None,
) -> dict[str, Any]:
    return {
        "content_valid": content_valid,
        "cleanup_confirmed": confirmed,
        "worker_reusable": False,
        "cleanup_diagnostics": asdict(diagnostic) if diagnostic is not None else None,
    }


Publisher = Callable[[dict[str, Any]], None]
publisher: ContextVar[Publisher | None] = ContextVar("publish_browser_outcome", default=None)
cleanup_failed: ContextVar[bool] = ContextVar("browser_cleanup_failed", default=False)


def publish(result: dict[str, Any]) -> None:
    sink = publisher.get()
    if sink is not None:
        sink(result)


def managed() -> bool:
    return publisher.get() is not None


def close_browser(close: Callable[[], Any]) -> None:
    """Record close failure without masking the fetch or reporting SDK details."""
    try:
        close()
    except Exception:
        cleanup_failed.set(True)
