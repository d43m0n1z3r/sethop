"""Shared helpers: command execution, hashing, atomic writes, small ANSI UI."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# Console styling (matches the installer palette, respects NO_COLOR / non-tty)
# ---------------------------------------------------------------------------

_PALETTE = {
    "fg": "\033[38;5;252m",
    "bright": "\033[38;5;255m",
    "sec": "\033[38;5;246m",
    "muted": "\033[38;5;241m",
    "accent": "\033[38;5;74m",
    "ok": "\033[38;5;78m",
    "warn": "\033[38;5;215m",
    "err": "\033[38;5;203m",
    "bold": "\033[1m",
    "reset": "\033[0m",
}


def color_enabled(stream=None) -> bool:
    stream = stream or os.sys.stdout
    if os.environ.get("NO_COLOR") is not None:
        return False
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def _c(text: str, *names: str) -> str:
    if not color_enabled():
        return text
    prefix = "".join(_PALETTE.get(n, "") for n in names)
    return f"{prefix}{text}{_PALETTE['reset']}" if prefix else text


def say(msg: str) -> None:
    print(f"  {_c(msg, 'fg')}")


def muted(msg: str) -> None:
    print(f"  {_c(msg, 'muted')}")


def ok(msg: str) -> None:
    print(f"  {_c('●', 'ok')} {msg}")


def warn(msg: str) -> None:
    print(f"  {_c('◐', 'warn')} {msg}")


def bad(msg: str) -> None:
    print(f"  {_c('✕', 'err')} {msg}", file=os.sys.stderr)


def info(msg: str) -> None:
    print(f"  {_c('•', 'accent')} {msg}")


def heading(title: str, subtitle: str = "") -> None:
    print()
    print(f"  {_c(title, 'bright', 'bold')}")
    if subtitle:
        print(f"  {_c(subtitle, 'sec')}")
    print()


# ---------------------------------------------------------------------------
# Subprocess execution
# ---------------------------------------------------------------------------

CommandResult = Tuple[Optional[int], str, str, Optional[str]]


def run_cmd(
    argv: Sequence[str],
    timeout: float = 30.0,
    env: Optional[Mapping[str, str]] = None,
    cwd: Optional[str] = None,
) -> CommandResult:
    """Run a command non-interactively. Returns (rc, stdout, stderr, error)."""
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            env=dict(env) if env is not None else None,
            cwd=cwd,
            errors="replace",
        )
        return proc.returncode, proc.stdout or "", proc.stderr or "", None
    except FileNotFoundError:
        return None, "", "", f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return None, "", "", f"timed out after {int(timeout)}s"
    except PermissionError as exc:
        return None, "", "", f"permission denied: {exc}"
    except OSError as exc:
        return None, "", "", str(exc)


def run_tty(argv: Sequence[str], timeout: float = 120.0, env: Optional[Mapping[str, str]] = None) -> CommandResult:
    """Run a command attached to the user's terminal (e.g. a sudo password prompt)."""
    try:
        proc = subprocess.run(
            list(argv),
            text=True,
            timeout=timeout,
            env=dict(env) if env is not None else None,
            errors="replace",
        )
        return proc.returncode, "", "", None
    except FileNotFoundError:
        return None, "", "", f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return None, "", "", f"timed out after {int(timeout)}s"
    except OSError as exc:
        return None, "", "", str(exc)


def run_cmd_attached(
    argv: Sequence[str],
    timeout: float = 60.0,
    env: Optional[Mapping[str, str]] = None,
) -> CommandResult:
    """Capture output while leaving stdin attached (sudo can prompt via /dev/tty)."""
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=dict(env) if env is not None else None,
            errors="replace",
        )
        return proc.returncode, proc.stdout or "", proc.stderr or "", None
    except FileNotFoundError:
        return None, "", "", f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return None, "", "", f"timed out after {int(timeout)}s"
    except OSError as exc:
        return None, "", "", str(exc)


def is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def run_cmd_stdin(
    argv: Sequence[str],
    stdin_text: str,
    timeout: float = 30.0,
    env: Optional[Mapping[str, str]] = None,
    cwd: Optional[str] = None,
) -> CommandResult:
    """Run a command supplying stdin_text (e.g. for `sudo -S -p ""`)."""
    try:
        proc = subprocess.run(
            list(argv),
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=dict(env) if env is not None else None,
            cwd=cwd,
            errors="replace",
        )
        return proc.returncode, proc.stdout or "", proc.stderr or "", None
    except FileNotFoundError:
        return None, "", "", f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return None, "", "", f"timed out after {int(timeout)}s"
    except PermissionError as exc:
        return None, "", "", f"permission denied: {exc}"
    except OSError as exc:
        return None, "", "", str(exc)


def is_sudo_password_required(
    rc: Optional[int],
    out: str = "",
    err: str = "",
    run_err: Optional[str] = None,
) -> bool:
    """Return True if a command failed because sudo requires a password."""
    if rc == 0 and run_err is None:
        return False
    combined = f"{out}\n{err}\n{run_err or ''}".lower()
    return any(
        tok in combined
        for tok in (
            "a password is required",
            "password is required",
            "no tty present and no askpass",
            "terminal is required to read the password",
        )
    )


def is_sudo_incorrect_password(
    rc: Optional[int],
    out: str = "",
    err: str = "",
) -> bool:
    """Return True if sudo rejected the supplied password."""
    if rc == 0:
        return False
    combined = f"{out}\n{err}".lower()
    return any(
        tok in combined
        for tok in (
            "sorry, try again",
            "incorrect password",
            "authentication failure",
        )
    )
    return hasattr(os, "geteuid") and os.geteuid() == 0


def make_priv_runner(
    env: Optional[Mapping[str, str]] = None,
    direct_runner=run_cmd,
):
    """Return a callable that runs a command as root (direct if root, else sudo).

    Tries passwordless sudo first (works with the narrowed sudoers allow-list),
    and falls back to an attached interactive sudo prompt for privileged
    operations that are not on the allow-list (e.g. unit file removal).
    """

    def _runner(
        argv: Sequence[str], timeout: float = 30.0, env: Optional[Mapping[str, str]] = None
    ) -> CommandResult:
        use_env = env if env is not None else env_holder
        if is_root():
            return direct_runner(argv, timeout=timeout, env=use_env)
        sudo = shutil.which("sudo", path=(use_env or os.environ).get("PATH")) or "sudo"
        rc, out, err, run_err = direct_runner(
            [sudo, "-n", *argv], timeout=timeout, env=use_env
        )
        if run_err is None and rc == 0:
            return rc, out, err, run_err
        return run_cmd_attached([sudo, *argv], timeout=timeout, env=use_env)

    env_holder = dict(os.environ if env is None else env)
    return _runner


# ---------------------------------------------------------------------------
# Filesystem helpers
# ---------------------------------------------------------------------------


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 256), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path: Path, data: bytes, mode: Optional[int] = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, mode: Optional[int] = None) -> None:
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def copy_file_atomic(src: Path, dest: Path, mode: Optional[int] = None) -> None:
    data = Path(src).read_bytes()
    if mode is None:
        mode = Path(src).stat().st_mode & 0o777
    atomic_write_bytes(dest, data, mode=mode)


def force_symlink(target: Path, link: Path) -> None:
    link = Path(link)
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp_link = link.parent / f".{link.name}.tmp-{os.getpid()}"
    try:
        tmp_link.unlink(missing_ok=True)
    except TypeError:  # Python < 3.8 fallback, kept for compatibility
        if tmp_link.exists() or tmp_link.is_symlink():
            tmp_link.unlink()
    os.symlink(str(target), str(tmp_link))
    os.replace(str(tmp_link), str(link))


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------


def parse_version(value: str) -> Tuple[int, int, int]:
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", str(value).strip())
    if not m:
        raise ValueError(f"invalid semantic version: {value!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def version_newer(candidate: str, current: str) -> bool:
    return parse_version(candidate) > parse_version(current)


def normalize_semver(value: str) -> str:
    parts = parse_version(value)
    return f"{parts[0]}.{parts[1]}.{parts[2]}"


__all__: List[str] = [
    "CommandResult",
    "atomic_write_bytes",
    "atomic_write_text",
    "bad",
    "color_enabled",
    "copy_file_atomic",
    "force_symlink",
    "heading",
    "info",
    "muted",
    "normalize_semver",
    "ok",
    "parse_version",
    "is_root",
    "is_sudo_incorrect_password",
    "is_sudo_password_required",
    "make_priv_runner",
    "run_cmd",
    "run_cmd_attached",
    "run_cmd_stdin",
    "run_tty",
    "say",
    "sha256_bytes",
    "sha256_file",
    "version_newer",
    "warn",
]
