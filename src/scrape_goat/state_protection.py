"""User-scoped protection for saved browser authentication state."""

from __future__ import annotations

import ctypes
import os
from typing import Protocol


class ProtectionUnavailable(RuntimeError):
    """The operating system cannot protect this user's session state."""


class StateProtector(Protocol):
    def seal(self, data: bytes) -> bytes: ...

    def open(self, data: bytes) -> bytes: ...


class WindowsStateProtector:
    """Windows DPAPI, current-user scope, with UI explicitly forbidden."""

    def seal(self, data: bytes) -> bytes:
        return b"SGDP1" + self._crypt(data, decrypt=False)

    def open(self, data: bytes) -> bytes:
        if not data.startswith(b"SGDP1"):
            raise ProtectionUnavailable("Unsupported protected session format")
        return self._crypt(data[5:], decrypt=True)

    @staticmethod
    def _crypt(data: bytes, *, decrypt: bool) -> bytes:
        if os.name != "nt":
            raise ProtectionUnavailable(
                "Persistent profiles currently require Windows user-scoped DPAPI"
            )

        # Keep the input buffer alive until DPAPI has finished with its pointer.
        class Blob(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_ubyte))]

        buffer = ctypes.create_string_buffer(data)
        source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        target = Blob()
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        function = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
        function.argtypes = [
            ctypes.POINTER(Blob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(Blob),
        ]
        function.restype = ctypes.c_int
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
            raise ProtectionUnavailable("User-scoped session protection failed")
        try:
            return ctypes.string_at(target.data, target.size)
        finally:
            kernel32.LocalFree(ctypes.cast(target.data, ctypes.c_void_p))
