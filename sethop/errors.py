"""Unified cross-platform error hierarchy, translation, and safe formatting."""

from __future__ import annotations

import errno
from typing import Any, Dict, Tuple

CLIENT_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)

_DISCONNECT_ERRNOS = frozenset(
    {
        errno.EPIPE,
        errno.ECONNRESET,
        errno.ECONNABORTED,
        errno.ESHUTDOWN,
    }
)
# Windows Winsock error codes (not defined on POSIX errno).
_DISCONNECT_WINERRORS = frozenset({10053, 10054, 10058})


class SethopError(RuntimeError):
    """Base structured error for CLI, web, and backend operations."""

    default_code = "E_ERROR"
    default_exit_code = 1

    def __init__(
        self,
        message: str,
        *,
        code: str = "",
        hint: str = "",
        exit_code: int = 0,
    ) -> None:
        super().__init__(message)
        self.message = str(message)
        self.code = code or self.default_code
        self.hint = hint
        self.exit_code = exit_code or self.default_exit_code

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "ok": False,
            "code": self.code,
            "error": self.message,
        }
        if self.hint:
            payload["hint"] = self.hint
        return payload


class ConfigError(SethopError):
    default_code = "E_CONFIG"
    default_exit_code = 2


class ValidationError(SethopError):
    default_code = "E_VALIDATION"
    default_exit_code = 2


class NetworkError(SethopError):
    default_code = "E_NETWORK"


class BindError(SethopError):
    default_code = "E_BIND"


class PermissionDeniedError(SethopError):
    default_code = "E_PERMISSION"


class NotFoundError(SethopError):
    default_code = "E_NOT_FOUND"


class OperationTimeoutError(SethopError):
    default_code = "E_TIMEOUT"


# Alias kept concise for callers that import TimeoutError_
TimeoutError_ = OperationTimeoutError


def is_client_disconnect(exc: BaseException) -> bool:
    """Return True if ``exc`` represents a peer closing a socket/pipe mid-response."""
    if isinstance(exc, CLIENT_DISCONNECT_ERRORS):
        return True
    if isinstance(exc, OSError):
        if exc.errno in _DISCONNECT_ERRNOS:
            return True
        winerr = getattr(exc, "winerror", None)
        if winerr in _DISCONNECT_WINERRORS:
            return True
    return False


def translate_os_error(exc: OSError, context: str = "") -> SethopError:
    """Map POSIX ``errno`` and Windows ``winerror`` codes into a ``SethopError``."""
    prefix = f"{context}: " if context else ""
    err_no = exc.errno
    winerr = getattr(exc, "winerror", None)
    detail = str(exc.strerror or exc)

    if err_no == errno.EADDRINUSE or winerr == 10048:
        return BindError(
            f"{prefix}address already in use ({detail})",
            hint="Stop the existing process or pass a different --bind HOST:PORT.",
        )
    if err_no in (errno.EACCES, errno.EPERM) or winerr in (5, 10013):
        return PermissionDeniedError(
            f"{prefix}permission denied ({detail})",
            hint="Check file/port permissions (use a port >= 1024 for unprivileged binds).",
        )
    if err_no == errno.ENOENT or winerr in (2, 3):
        return NotFoundError(
            f"{prefix}not found ({detail})",
            hint="Verify the path exists and re-run setup if a required file is missing.",
        )
    if err_no == errno.ENOSPC or winerr == 112:
        return SethopError(
            f"{prefix}no space left on device ({detail})",
            code="E_DISK_FULL",
            hint="Free disk space and retry.",
        )
    if err_no == errno.ECONNREFUSED or winerr == 10061:
        return NetworkError(
            f"{prefix}connection refused ({detail})",
            hint="Ensure the target proxy or service is running and listening.",
        )
    if err_no == errno.ETIMEDOUT or winerr == 10060 or isinstance(exc, TimeoutError):
        return OperationTimeoutError(
            f"{prefix}operation timed out ({detail})",
            hint="Check network connectivity or increase the timeout.",
        )
    if isinstance(exc, PermissionError):
        return PermissionDeniedError(f"{prefix}permission denied ({detail})")
    if isinstance(exc, FileNotFoundError):
        return NotFoundError(f"{prefix}not found ({detail})")
    return SethopError(f"{prefix}{detail}", code="E_OS")


def format_exception_payload(exc: BaseException) -> Tuple[int, Dict[str, Any]]:
    """Return ``(exit_code, json_safe_payload)`` without leaking tracebacks or secrets."""
    if isinstance(exc, KeyboardInterrupt):
        return 130, {"ok": False, "code": "E_CANCELLED", "error": "interrupted"}
    if is_client_disconnect(exc):
        return 0, {"ok": False, "code": "E_DISCONNECTED", "error": "client disconnected"}
    if isinstance(exc, SethopError):
        return exc.exit_code, exc.to_dict()

    cls_name = type(exc).__name__
    if cls_name == "IntegrityError":
        return 1, {"ok": False, "code": "E_INTEGRITY", "error": str(exc)}
    if cls_name == "TOMLDecodeError":
        return 2, {
            "ok": False,
            "code": "E_CONFIG",
            "error": str(exc),
            "hint": "Run 'sethop config validate' to inspect config syntax errors.",
        }
    if isinstance(exc, ValueError):
        return 2, {"ok": False, "code": "E_VALIDATION", "error": str(exc)}
    if isinstance(exc, PermissionError):
        err = translate_os_error(exc)
        return err.exit_code, err.to_dict()
    if isinstance(exc, OSError):
        err = translate_os_error(exc)
        return err.exit_code, err.to_dict()
    return 1, {
        "ok": False,
        "code": "E_INTERNAL",
        "error": str(exc) or cls_name,
        "hint": "Set SETHOP_DEBUG=1 to inspect the full traceback.",
    }


__all__ = [
    "BindError",
    "CLIENT_DISCONNECT_ERRORS",
    "ConfigError",
    "NetworkError",
    "NotFoundError",
    "OperationTimeoutError",
    "PermissionDeniedError",
    "SethopError",
    "TimeoutError_",
    "ValidationError",
    "format_exception_payload",
    "is_client_disconnect",
    "translate_os_error",
]
