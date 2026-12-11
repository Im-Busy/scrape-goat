"""Scoped session selection and protected, single-writer profile storage."""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from scrape_goat._outcome import CleanupDiagnostic, outcome_fields
from scrape_goat.state_protection import (
    ProtectionUnavailable,
    StateProtector,
    WindowsStateProtector,
)

MAX_PROFILE_BYTES = 16 * 1024 * 1024
RESERVED_NAMES = frozenset({"auto", "none", "ask", "bindings", "registry"})


class SessionInteractionRequired(RuntimeError):
    """A safe, machine-readable request for human selection or reauthentication."""

    def __init__(self, reason: str, message: str, profile: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.profile = profile
        self.cleanup_confirmed: bool | None = None
        self.cleanup_diagnostic: CleanupDiagnostic | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            **outcome_fields(False, self.cleanup_confirmed, self.cleanup_diagnostic),
            "ok": False,
            "interaction_required": True,
            "error": {"type": type(self).__name__, "reason": self.reason, "message": str(self)},
            "session": {"profile": self.profile},
        }


def profile_name(name: str) -> str:
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name)
        or name in RESERVED_NAMES
    ):
        raise ValueError("Profile names must be lowercase aliases, not paths or reserved modes")
    return name


def session_origin(url: str) -> str:
    """Exact origin scope; only HTTPS or a loopback HTTP fixture is accepted."""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid session URL") from None
    if (
        not host
        or parsed.username is not None
        or parsed.password is not None
        or any(char.isspace() for char in url)
        or parsed.scheme not in {"http", "https"}
        or (parsed.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"})
    ):
        raise ValueError(
            "Sessions require HTTPS without URL credentials (HTTP loopback is allowed)"
        )
    host = host.encode("idna").decode("ascii")
    host = f"[{host}]" if ":" in host else host
    suffix = f":{port}" if port and port != (443 if parsed.scheme == "https" else 80) else ""
    return f"{parsed.scheme}://{host}{suffix}"


def _ordinary(path: Path) -> None:
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise SessionInteractionRequired(
                "protected_storage_unavailable",
                "Session store is inaccessible",
            ) from None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise SessionInteractionRequired("unsafe_store", "Session store cannot traverse links")


@dataclass(frozen=True)
class SessionProfile:
    name: str
    account: str
    origins: tuple[str, ...]
    state: dict[str, Any]
    created_at: float
    updated_at: float
    verification_url: str
    verification_selector: str | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "version": 1,
            "name": self.name,
            "account": self.account,
            "origins": list(self.origins),
            "state": self.state,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "verification_url": self.verification_url,
            "verification_selector": self.verification_selector,
            "consent": "user-approved-persistence",
        }


def validate_state(state: Any, origins: tuple[str, ...]) -> dict[str, Any]:
    """Reject state for unapproved sites before browser creation or a store write."""
    if not isinstance(state, dict) or not isinstance(state.get("cookies", []), list):
        raise ValueError("Invalid browser state")
    hosts = {host for origin in origins if (host := urlsplit(origin).hostname) is not None}
    for cookie in state.get("cookies", []):
        if not isinstance(cookie, dict) or not isinstance(cookie.get("domain"), str):
            raise ValueError("Invalid cookie scope")
        domain = cookie["domain"].lstrip(".").lower()
        if not domain or not any(host == domain or host.endswith("." + domain) for host in hosts):
            raise ValueError("Browser state contains an unapproved cookie domain")
    entries = state.get("origins", [])
    if not isinstance(entries, list):
        raise ValueError("Invalid browser origin state")
    for entry in entries:
        if not isinstance(entry, dict) or session_origin(entry.get("origin", "")) not in origins:
            raise ValueError("Browser state contains an unapproved origin")
    return state


class ProfileLease:
    def __init__(self, store: ProfileStore, name: str, profile: SessionProfile | None) -> None:
        self.store = store
        self.name = name
        self.profile = profile
        self.active = True

    def commit(self, profile: SessionProfile) -> None:
        if not self.active or profile.name != self.name:
            raise RuntimeError("Profile lease is not active")
        if self.profile is not None and (
            profile.account != self.profile.account or profile.origins != self.profile.origins
        ):
            raise SessionInteractionRequired(
                "scope_changed",
                "Create a separate profile for a different account or site scope",
                self.name,
            )
        validate_state(profile.state, profile.origins)
        self.store._write(self.store.root / f"{self.name}.sgp", profile.payload())
        self.profile = profile


class ProfileStore:
    """No plaintext fallback, directory crawling, legacy cache import or automatic deletion."""

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        protector: StateProtector | None = None,
    ) -> None:
        configured = root or os.environ.get("SCRAPE_GOAT_SESSION_DIR")
        self.root = (
            Path(configured)
            if configured
            else (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "scrape-goat" / "sessions")
        )
        self.root = self.root.absolute()
        self.protector = protector or WindowsStateProtector()

    def resolve(
        self,
        url: str,
        selection: str = "auto",
        *,
        scope: str | None = None,
        require_auth: bool = False,
    ) -> str | None:
        if selection == "none":
            if require_auth:
                raise SessionInteractionRequired(
                    "authentication_required", "Select an account profile"
                )
            return None
        if selection == "ask":
            raise SessionInteractionRequired(
                "selection_required", "Select or enroll a session profile"
            )
        if selection != "auto":
            return profile_name(selection)
        if scope is not None:
            origin = session_origin(url)
            bindings = self._read(self.root / "bindings.sgp", missing={})
            names = bindings.get(self._binding_key(scope, origin), [])
            if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
                raise SessionInteractionRequired("invalid_store", "Session bindings are invalid")
            if len(names) > 1:
                raise SessionInteractionRequired(
                    "ambiguous_profile", "Select the intended account profile"
                )
            if names:
                return profile_name(names[0])
        if require_auth:
            raise SessionInteractionRequired(
                "selection_required", "No approved session binding exists"
            )
        return None

    @staticmethod
    def _binding_key(scope: str, origin: str) -> str:
        if not scope or len(scope) > 128 or any(ord(char) < 32 for char in scope):
            raise ValueError("Session scope must be a nonempty label of at most 128 characters")
        return f"{scope}\n{origin}"

    @contextmanager
    def lease(
        self,
        name: str,
        url: str,
        *,
        allow_create: bool = False,
    ) -> Iterator[ProfileLease]:
        name = profile_name(name)
        origin = session_origin(url)
        with self._lock(name, create=allow_create):
            payload = self._read(self.root / f"{name}.sgp", missing={})
            profile = self._profile(payload, name) if payload else None
            if profile is None and not allow_create:
                raise SessionInteractionRequired(
                    "profile_missing", "Enroll this profile first", name
                )
            if profile is not None and origin not in profile.origins:
                raise SessionInteractionRequired(
                    "scope_mismatch", "Site is outside this profile's scope", name
                )
            lease = ProfileLease(self, name, profile)
            try:
                yield lease
            finally:
                lease.active = False

    def bind(self, name: str, url: str, scope: str) -> None:
        """Remember explicit scoped consent; multiple choices remain visibly ambiguous."""
        name = profile_name(name)
        origin = session_origin(url)
        key = self._binding_key(scope, origin)
        with self.lease(name, url):
            with self._lock("registry", create=True):
                bindings = self._read(self.root / "bindings.sgp", missing={})
                names = bindings.get(key, [])
                if not isinstance(names, list) or any(not isinstance(item, str) for item in names):
                    raise SessionInteractionRequired(
                        "invalid_store", "Session bindings are invalid"
                    )
                bindings[key] = sorted(set([*names, name]))
                self._write(self.root / "bindings.sgp", bindings)

    def _ensure_root(self, *, create: bool) -> None:
        _ordinary(self.root)
        if create:
            # Confirm protection is available before creating persistent storage.
            try:
                self.protector.seal(b"storage-preflight")
            except ProtectionUnavailable:
                raise SessionInteractionRequired(
                    "protected_storage_unavailable",
                    "OS-protected session storage is unavailable",
                ) from None
            try:
                self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            except OSError:
                raise SessionInteractionRequired(
                    "protected_storage_unavailable",
                    "Session store cannot be created",
                ) from None
        if not self.root.is_dir():
            raise SessionInteractionRequired("profile_missing", "No session store is enrolled")

    @contextmanager
    def _lock(self, name: str, *, create: bool) -> Iterator[None]:
        self._ensure_root(create=create)
        lock = self.root / f".{name}.lock"
        _ordinary(lock)
        try:
            lock.mkdir(mode=0o700)
        except FileExistsError:
            raise SessionInteractionRequired(
                "profile_busy",
                "This session profile is busy; retry after its owner finishes",
                None if name == "registry" else name,
            ) from None
        except OSError:
            raise SessionInteractionRequired(
                "protected_storage_unavailable",
                "Session lease cannot be acquired",
            ) from None
        try:
            yield
        finally:
            # Only the empty directory created by this lease is removed.
            try:
                lock.rmdir()
            except OSError:
                raise SessionInteractionRequired(
                    "profile_busy",
                    "Session lease release could not be confirmed",
                    None if name == "registry" else name,
                ) from None

    def _read(self, path: Path, *, missing: dict[str, Any]) -> dict[str, Any]:
        _ordinary(path)
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_PROFILE_BYTES:
                raise ValueError("Invalid state file")
            plain = self.protector.open(path.read_bytes())
            if len(plain) > MAX_PROFILE_BYTES:
                raise ValueError("State too large")
            payload = json.loads(plain)
            if not isinstance(payload, dict):
                raise ValueError("Invalid state object")
            return payload
        except FileNotFoundError:
            return missing
        except (OSError, ValueError, ProtectionUnavailable):
            raise SessionInteractionRequired(
                "protected_storage_unavailable",
                "Protected session state cannot be read",
            ) from None

    def _write(self, path: Path, payload: dict[str, Any]) -> None:
        _ordinary(path)
        data = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("utf-8")
        if len(data) > MAX_PROFILE_BYTES:
            raise ValueError("Browser state exceeds the profile size limit")
        try:
            sealed = self.protector.seal(data)
            descriptor, temporary = tempfile.mkstemp(prefix=".session-", dir=self.root)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(sealed)
                    stream.flush()
                    os.fsync(stream.fileno())
                _ordinary(path)
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        except (OSError, ProtectionUnavailable):
            raise SessionInteractionRequired(
                "protected_storage_unavailable",
                "Protected session state could not be saved",
            ) from None

    @staticmethod
    def _profile(payload: dict[str, Any], name: str) -> SessionProfile:
        try:
            origins = payload["origins"]
            if (
                payload["version"] != 1
                or payload["name"] != name
                or payload["consent"] != "user-approved-persistence"
                or not isinstance(origins, list)
                or not origins
                or any(
                    not isinstance(item, str) or session_origin(item) != item for item in origins
                )
                or not isinstance(payload["account"], str)
                or not payload["account"].strip()
            ):
                raise ValueError("Invalid profile metadata")
            selector = payload.get("verification_selector")
            if selector is not None and not isinstance(selector, str):
                raise ValueError("Invalid verification selector")
            verification = payload["verification_url"]
            if session_origin(verification) not in origins:
                raise ValueError("Invalid verification scope")
            return SessionProfile(
                name,
                payload["account"],
                tuple(origins),
                validate_state(payload["state"], tuple(origins)),
                float(payload["created_at"]),
                float(payload["updated_at"]),
                verification,
                selector,
            )
        except (KeyError, TypeError, ValueError):
            raise SessionInteractionRequired(
                "invalid_profile", "Protected profile is invalid", name
            ) from None


def new_profile(
    name: str,
    account: str,
    origins: tuple[str, ...],
    state: dict[str, Any],
    verification_url: str,
    selector: str | None = None,
) -> SessionProfile:
    if not account.strip() or len(account) > 128 or any(ord(char) < 32 for char in account):
        raise ValueError("An account label is required (not a password or token)")
    normalized = tuple(sorted({session_origin(item) for item in origins}))
    if session_origin(verification_url) not in normalized:
        raise ValueError("Verification URL must be in the approved profile scope")
    now = time.time()
    return SessionProfile(
        profile_name(name),
        account,
        normalized,
        validate_state(state, normalized),
        now,
        now,
        verification_url,
        selector,
    )
