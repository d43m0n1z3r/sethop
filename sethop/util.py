"""Shared helpers: command execution, hashing, atomic writes, small ANSI UI."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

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


_GLYPH_ASCII_MAP = str.maketrans(
    {
        "●": "+",
        "◐": "!",
        "✕": "x",
        "•": "*",
        "─": "-",
        "·": "-",
        "…": "...",
    }
)


def safe_print(text: str, *, stream=None) -> None:
    """Print text safely on legacy Windows codepages and closed POSIX pipes."""
    target = stream if stream is not None else os.sys.stdout
    try:
        print(text, file=target)
    except UnicodeEncodeError:
        ascii_text = text.translate(_GLYPH_ASCII_MAP)
        encoding = getattr(target, "encoding", None) or "ascii"
        safe_text = ascii_text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        try:
            print(safe_text, file=target)
        except BrokenPipeError:
            pass
        except OSError:
            pass
    except BrokenPipeError:
        pass
    except OSError:
        pass


def say(msg: str) -> None:
    safe_print(f"  {_c(msg, 'fg')}")


def muted(msg: str) -> None:
    safe_print(f"  {_c(msg, 'muted')}")


def ok(msg: str) -> None:
    safe_print(f"  {_c('●', 'ok')} {msg}")


def warn(msg: str) -> None:
    safe_print(f"  {_c('◐', 'warn')} {msg}")


def bad(msg: str) -> None:
    safe_print(f"  {_c('✕', 'err')} {msg}", stream=os.sys.stderr)


def info(msg: str) -> None:
    safe_print(f"  {_c('•', 'accent')} {msg}")


def heading(title: str, subtitle: str = "") -> None:
    safe_print("")
    safe_print(f"  {_c(title, 'bright', 'bold')}")
    if subtitle:
        safe_print(f"  {_c(subtitle, 'sec')}")
    safe_print("")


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
    except (OSError, ValueError, UnicodeError) as exc:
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
    except (OSError, ValueError, UnicodeError) as exc:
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
    except (OSError, ValueError, UnicodeError) as exc:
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
    except (OSError, ValueError, UnicodeError) as exc:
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
# Daemon / PID helpers
# ---------------------------------------------------------------------------


def is_pid_alive(pid: int) -> bool:
    """Return True if a local process with ``pid`` appears to be alive."""
    if pid <= 0:
        return False
    if os.name == "nt":
        rc, out, _, err = run_cmd(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], timeout=5.0)
        if err or rc != 0 or not out:
            return False
        target = str(pid)
        for row in csv.reader(out.splitlines()):
            if len(row) >= 2 and row[1].strip() == target:
                return True
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def read_pid_state(path: Path) -> Optional[Dict[str, Any]]:
    """Read a JSON daemon state file, returning None if missing or malformed."""
    p = Path(path)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def write_pid_state(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write a JSON daemon state file with restricted POSIX perms."""
    atomic_write_text(
        Path(path),
        json.dumps(dict(payload), indent=2) + "\n",
        mode=0o600 if os.name != "nt" else None,
    )


def remove_pid_state(path: Path, expected_pid: Optional[int] = None) -> None:
    """Remove a JSON daemon state file if owned by ``expected_pid`` (or unconditionally)."""
    p = Path(path)
    if expected_pid is not None:
        cur = read_pid_state(p)
        if not cur or int(cur.get("pid") or 0) != expected_pid:
            return
    try:
        p.unlink()
    except OSError:
        pass


def spawn_detached_python(
    args: Sequence[str],
    log_path: Path,
    *,
    env: Optional[Mapping[str, str]] = None,
    add_pkg_root: Optional[Path] = None,
) -> subprocess.Popen:
    """Spawn a detached background Python process redirecting stdio to ``log_path``."""
    import sys as _sys

    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    child_env = dict(os.environ if env is None else env)
    if add_pkg_root is not None:
        pkg_root = str(Path(add_pkg_root).resolve())
        existing_pypath = child_env.get("PYTHONPATH", "")
        pypath_parts = [p for p in existing_pypath.split(os.pathsep) if p] if existing_pypath else []
        if pkg_root not in pypath_parts:
            pypath_parts.insert(0, pkg_root)
        child_env["PYTHONPATH"] = os.pathsep.join(pypath_parts)

    argv = [_sys.executable, *args]
    log_fh = log_path.open("ab")
    kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": log_fh,
        "stderr": log_fh,
        "env": child_env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
    else:
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen(argv, **kwargs)
    finally:
        try:
            log_fh.close()
        except OSError:
            pass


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
    "is_pid_alive",
    "is_root",
    "is_sudo_incorrect_password",
    "is_sudo_password_required",
    "make_priv_runner",
    "read_pid_state",
    "remove_pid_state",
    "run_cmd",
    "run_cmd_attached",
    "run_cmd_stdin",
    "run_tty",
    "safe_print",
    "say",
    "sha256_bytes",
    "sha256_file",
    "spawn_detached_python",
    "version_newer",
    "warn",
    "write_pid_state",
]
