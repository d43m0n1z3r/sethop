"""Native Python egress rotation, readiness verification, auto-resume, and fast guard.

Replaces slow shell polling loops with deterministic, MASQUE-enforcing,
proxy- and opencode.ai-verified hops and fast stuck-session continuation.
Pure Python standard library only (Python 3.9+ compatible).
"""

from __future__ import annotations

import csv
import ipaddress
import json
import os
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .config import ConfigResult, load_config
from .history import HistoryStore
from .logscan import LogScanner
from .paths import Paths
from .probes import (
    ConnectorFn,
    EgressFetcherFn,
    RunnerFn,
    check_proxy_port,
    probe_egress_ip,
    resolve_runtime_paths,
    warp_cmd,
)
from .util import (
    atomic_write_text,
    is_pid_alive as _is_pid_alive,
    read_pid_state as _read_json_file,
    remove_pid_state as _remove_pid_state,
    run_cmd,
    spawn_detached_python,
    write_pid_state as _write_pid_state,
)

OpencodeFetcherFn = Callable[[str, float], Tuple[Optional[int], Optional[int], str]]

_MAX_BURNT_ENTRIES = 200
_REWALL_SECONDS = 180
_FAILED_HOPS_MAX = 15
_BACKOFF_PAUSE_SECONDS = 180
_STUCK_LOOKBACK_SECONDS = 30 * 60
_CONTINUE_MAX_AGE_SECONDS = 30 * 60


# ---------------------------------------------------------------------------
# Guard state & burnt /64 prefix pool
# ---------------------------------------------------------------------------


def prefix_key(ip_str: str) -> str:
    """Normalize an IPv6 address to its /64 CIDR prefix or return IPv4 exact."""
    raw = (ip_str or "").strip()
    if not raw:
        return ""
    try:
        addr = ipaddress.ip_address(raw)
        if isinstance(addr, ipaddress.IPv6Address):
            return str(ipaddress.IPv6Network(f"{addr}/64", strict=False))
        return str(addr)
    except ValueError:
        return raw


def _legacy_m64(ip_str: str) -> str:
    raw = (ip_str or "").strip().lower()
    if ":" not in raw:
        return raw
    return ":".join(raw.split(":")[:4])


def _next_reset_epoch(reset_time_utc: str = "01:05", now: Optional[float] = None) -> int:
    ts = time.time() if now is None else now
    dt_now = datetime.fromtimestamp(ts, tz=timezone.utc)
    try:
        hour_s, min_s = reset_time_utc.split(":", 1)
        hour, minute = int(hour_s), int(min_s)
    except ValueError:
        hour, minute = 1, 5
    target = dt_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= dt_now:
        target = target + timedelta(days=1)
    return int(target.timestamp())


def default_guard_state() -> Dict[str, Any]:
    return {
        "blacklist": [],
        "burnt_until": {},
        "offset": 0,
        "last_hop": 0,
        "last_ok_hop": 0,
        "hops": 0,
        "failed_hops": 0,
        "backoff_until": 0,
        "hop_counted": 0,
        "current": "",
    }


def load_guard_state(state_file: Optional[Path]) -> Dict[str, Any]:
    state = default_guard_state()
    if state_file is None or not state_file.is_file():
        return state
    try:
        raw = json.loads(state_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            state.update(raw)
    except (OSError, ValueError, TypeError):
        return state
    if not isinstance(state.get("burnt_until"), dict):
        state["burnt_until"] = {}
    if not isinstance(state.get("blacklist"), list):
        state["blacklist"] = []
    for key in ("offset", "last_hop", "last_ok_hop", "hops", "failed_hops", "backoff_until", "hop_counted"):
        try:
            state[key] = int(state.get(key, 0) or 0)
        except (ValueError, TypeError):
            state[key] = 0
    if not isinstance(state.get("current"), str):
        state["current"] = str(state.get("current") or "")
    return state


def save_guard_state(state_file: Optional[Path], state: Mapping[str, Any]) -> None:
    if state_file is None:
        return
    try:
        atomic_write_text(
            state_file,
            json.dumps(dict(state), indent=2, sort_keys=True) + "\n",
            mode=0o600 if os.name != "nt" else None,
        )
    except OSError:
        pass


def prune_burnt(state: Dict[str, Any], now: Optional[float] = None) -> None:
    ts = time.time() if now is None else now
    bu = state.get("burnt_until")
    if not isinstance(bu, dict):
        bu = {}
    active: Dict[str, int] = {}
    for k, v in bu.items():
        try:
            exp = int(float(v))
        except (ValueError, TypeError):
            continue
        if exp > ts and k:
            active[str(k)] = exp
    if len(active) > _MAX_BURNT_ENTRIES:
        ordered = sorted(active.items(), key=lambda kv: kv[1])[-_MAX_BURNT_ENTRIES:]
        active = dict(ordered)
    state["burnt_until"] = active
    state["blacklist"] = list(active.keys())


def burn_ip(
    state: Dict[str, Any],
    ip_str: str,
    reset_time_utc: str = "01:05",
    now: Optional[float] = None,
) -> Optional[str]:
    key = prefix_key(ip_str)
    if not key:
        return None
    ts = time.time() if now is None else now
    prune_burnt(state, now=ts)
    exp = _next_reset_epoch(reset_time_utc, now=ts)
    bu: Dict[str, int] = dict(state.get("burnt_until") or {})
    bu[key] = exp
    if len(bu) > _MAX_BURNT_ENTRIES:
        ordered = sorted(bu.items(), key=lambda kv: kv[1])[-_MAX_BURNT_ENTRIES:]
        bu = dict(ordered)
    state["burnt_until"] = bu
    state["blacklist"] = list(bu.keys())
    return key


def is_burnt(state: Mapping[str, Any], ip_str: str, now: Optional[float] = None) -> bool:
    raw = (ip_str or "").strip()
    if not raw:
        return False
    ts = time.time() if now is None else now
    pkey = prefix_key(raw)
    legacy = _legacy_m64(raw)
    candidates = {raw, pkey, legacy}
    try:
        target_addr = ipaddress.ip_address(raw)
    except ValueError:
        target_addr = None

    bu = state.get("burnt_until")
    if isinstance(bu, dict):
        for entry, exp_raw in bu.items():
            try:
                if float(exp_raw) <= ts:
                    continue
            except (ValueError, TypeError):
                continue
            ekey = str(entry).strip()
            if ekey in candidates:
                return True
            if target_addr is not None and "/" in ekey:
                try:
                    if target_addr in ipaddress.ip_network(ekey, strict=False):
                        return True
                except ValueError:
                    continue
            if target_addr is not None and ":" in ekey and "/" not in ekey and legacy and ekey.lower() == legacy:
                return True
            if target_addr is not None and isinstance(target_addr, ipaddress.IPv6Address):
                try:
                    if prefix_key(ekey) == pkey:
                        return True
                except ValueError:
                    continue

    bl = state.get("blacklist")
    if isinstance(bl, list) and not isinstance(bu, dict):
        for entry in bl:
            ekey = str(entry).strip()
            if not ekey:
                continue
            if ekey in candidates:
                return True
            if target_addr is not None and "/" in ekey:
                try:
                    if target_addr in ipaddress.ip_network(ekey, strict=False):
                        return True
                except ValueError:
                    continue
    return False


def recycle_oldest(state: Dict[str, Any]) -> Optional[str]:
    bu = state.get("burnt_until")
    if not isinstance(bu, dict) or not bu:
        return None
    oldest_key = min(bu, key=lambda k: float(bu[k] or 0))
    bu.pop(oldest_key, None)
    state["burnt_until"] = bu
    state["blacklist"] = list(bu.keys())
    return str(oldest_key)


class BurntPool:
    """Thin OOP wrapper over guard state.json for burnt /64 prefix tracking."""

    def __init__(self, state_file: Optional[Path], reset_time_utc: str = "01:05") -> None:
        self.state_file = state_file
        self.reset_time_utc = reset_time_utc
        self.state: Dict[str, Any] = load_guard_state(state_file)

    def burn(self, ip_str: str, now: Optional[float] = None) -> Optional[str]:
        return burn_ip(self.state, ip_str, reset_time_utc=self.reset_time_utc, now=now)

    def is_burnt(self, ip_str: str, now: Optional[float] = None) -> bool:
        return is_burnt(self.state, ip_str, now=now)

    def recycle_oldest(self) -> Optional[str]:
        return recycle_oldest(self.state)

    def save(self) -> None:
        save_guard_state(self.state_file, self.state)


# ---------------------------------------------------------------------------
# Readiness probe: verify HTTPS reachability to opencode.ai through proxy
# ---------------------------------------------------------------------------


def _default_opencode_fetch(proxy_url: str, timeout: float) -> Tuple[Optional[int], Optional[int], str]:
    start = time.monotonic()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    )
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(
            "https://opencode.ai",
            method=method,
            headers={"User-Agent": "sethop-router/1.0"},
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                code = int(getattr(resp, "status", 200))
                latency = int((time.monotonic() - start) * 1000)
                return code, latency, ""
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            if code == 405 and method == "HEAD":
                continue
            latency = int((time.monotonic() - start) * 1000)
            return code, latency, ""
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return None, int((time.monotonic() - start) * 1000), str(exc)
    return None, int((time.monotonic() - start) * 1000), "method not allowed"


def probe_opencode_ready(
    proxy_host: str = "127.0.0.1",
    proxy_port: int = 40000,
    timeout: float = 5.0,
    opencode_fetcher: Optional[OpencodeFetcherFn] = None,
) -> Tuple[bool, Optional[int], Optional[int], str]:
    """Verify proxy + TLS + Cloudflare edge reachability to https://opencode.ai."""
    proxy_url = f"http://{proxy_host}:{proxy_port}"
    fn = opencode_fetcher or _default_opencode_fetch
    try:
        code, latency, err = fn(proxy_url, timeout)
    except Exception as exc:
        return False, None, None, str(exc)
    if code is not None and 100 <= code < 500:
        return True, code, latency, ""
    if code is not None:
        return False, code, latency, f"HTTP {code}"
    return False, None, latency, err or "unreachable"


# ---------------------------------------------------------------------------
# Draft clearing & fast stuck-session auto-resume
# ---------------------------------------------------------------------------


def clear_opencode_drafts(home: Path, paths: Optional[Paths] = None) -> int:
    """Clear client-side rate-limit lockouts from drafts.sqlite files."""
    candidates: List[Path] = [
        home / ".config" / "ai.opencode.desktop" / "drafts.sqlite",
        home / ".local" / "share" / "opencode" / "drafts.sqlite",
        home / "Library" / "Application Support" / "ai.opencode.desktop" / "drafts.sqlite",
    ]

    is_windows = (paths is not None and paths.platform == "windows") or os.name == "nt"
    appdata: Optional[Path] = None
    local_appdata: Optional[Path] = None
    if paths is not None and paths.appdata is not None:
        appdata = Path(paths.appdata)
    elif os.environ.get("APPDATA"):
        appdata = Path(os.environ["APPDATA"])
    elif is_windows:
        appdata = home / "AppData" / "Roaming"

    if paths is not None and paths.local_appdata is not None:
        local_appdata = Path(paths.local_appdata)
    elif os.environ.get("LOCALAPPDATA"):
        local_appdata = Path(os.environ["LOCALAPPDATA"])
    elif is_windows:
        local_appdata = home / "AppData" / "Local"

    if appdata is not None:
        candidates.append(appdata / "ai.opencode.desktop" / "drafts.sqlite")
    if local_appdata is not None:
        candidates.append(local_appdata / "opencode" / "drafts.sqlite")

    seen: set[str] = set()
    cleared = 0
    for db in candidates:
        key = str(db)
        if key in seen:
            continue
        seen.add(key)
        if not db.is_file():
            continue
        con = None
        try:
            con = sqlite3.connect(str(db), timeout=2.0)
            cur = con.execute(
                "DELETE FROM state WHERE key IN ('free-limit', 'go-upsell') "
                "OR key LIKE '%free%limit%' OR key LIKE '%quota%exceeded%' OR key LIKE '%upsell%'"
            )
            cleared += max(0, int(cur.rowcount or 0))
            con.commit()
        except (sqlite3.Error, OSError):
            continue
        finally:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
    return cleared


def find_stuck_sessions(
    db_path: Path,
    max_age_s: int = _STUCK_LOOKBACK_SECONDS,
    now: Optional[float] = None,
) -> List[Tuple[str, Optional[str]]]:
    """Return [(session_id, directory)] whose latest message is a free-limit error."""
    if not db_path.is_file():
        return []
    ts = time.time() if now is None else now
    since_ms = (ts - max_age_s) * 1000.0
    con = None
    try:
        con = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
        rows = con.execute(
            "SELECT m.session_id, m.data FROM session_message m JOIN ("
            "  SELECT session_id, MAX(seq) AS s FROM session_message WHERE session_id IN ("
            "    SELECT DISTINCT session_id FROM session_message WHERE type = 'idle' AND time_created >= ?"
            "  ) GROUP BY session_id"
            ") last ON m.session_id = last.session_id AND m.seq = last.s "
            "WHERE m.type = 'idle' AND m.time_created >= ?",
            (since_ms, since_ms),
        ).fetchall()
        sids = [str(s) for s, data in rows if s and "provider.free-limit" in str(data or "")]
        if not sids:
            return []
        result: List[Tuple[str, Optional[str]]] = []
        for sid in sids:
            cwd: Optional[str] = None
            try:
                r = con.execute("SELECT directory FROM session_v2 WHERE id = ?", (sid,)).fetchone()
                if r and r[0] and os.path.isdir(str(r[0])):
                    cwd = str(r[0])
            except sqlite3.Error:
                pass
            result.append((sid, cwd))
        return result
    except (sqlite3.Error, OSError):
        return []
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass


def _is_executable_candidate(cand: str, is_windows: bool) -> bool:
    if not cand or not os.path.isfile(cand):
        return False
    if is_windows:
        ext = os.path.splitext(cand)[1].lower()
        if ext in (".exe", ".cmd", ".bat", ".com"):
            return True
    return os.access(cand, os.X_OK)


def find_real_opencode_binary(paths: Paths, env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Find the real opencode executable, never returning the zen-lane.sh shim."""
    env_map = os.environ if env is None else env
    is_windows = paths.platform == "windows" or os.name == "nt"
    search_path = env_map.get("PATH")

    candidates: List[str] = []
    override = env_map.get("OUC_REAL_BIN", "")
    if override:
        candidates.append(override)

    if is_windows:
        which_exe = shutil.which("opencode.exe", path=search_path)
        if which_exe:
            candidates.append(which_exe)
        local_appdata = (
            Path(paths.local_appdata)
            if paths.local_appdata is not None
            else Path(env_map["LOCALAPPDATA"])
            if env_map.get("LOCALAPPDATA")
            else paths.home / "AppData" / "Local"
        )
        appdata = (
            Path(paths.appdata)
            if paths.appdata is not None
            else Path(env_map["APPDATA"])
            if env_map.get("APPDATA")
            else paths.home / "AppData" / "Roaming"
        )
        userprofile = Path(env_map["USERPROFILE"]) if env_map.get("USERPROFILE") else paths.home
        candidates.extend(
            [
                str(local_appdata / "opencode" / "opencode.exe"),
                str(userprofile / ".opencode" / "bin" / "opencode.exe"),
                str(paths.home / ".opencode" / "bin" / "opencode.exe"),
                str(appdata / "npm" / "opencode.cmd"),
            ]
        )
    else:
        candidates.extend(
            [
                str(paths.real_opencode),
                str(paths.openhop_data_dir / "real-opencode"),
                "/opt/homebrew/bin/opencode",
                "/usr/local/bin/opencode",
                "/usr/bin/opencode",
            ]
        )
        which_posix = shutil.which("opencode", path=search_path)
        if which_posix:
            candidates.append(which_posix)

    seen: set[str] = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        if not _is_executable_candidate(cand, is_windows=is_windows):
            continue
        try:
            with open(cand, "rb") as fh:
                head = fh.read(4096)
        except OSError:
            continue
        if b"zen-lane.sh" in head or b"sethop-lane" in head:
            continue
        if b"openhop" in head and (
            head.startswith(b"#!") or (is_windows and cand.lower().endswith((".cmd", ".bat")))
        ):
            continue
        if not is_windows:
            try:
                from .desktop import is_desktop_gui_binary

                if is_desktop_gui_binary(cand, paths, env=env_map):
                    continue
            except Exception:
                pass
        return cand
    return None


def _parse_ps_elapsed(raw: str) -> Optional[int]:
    """Parse elapsed time from POSIX ps `etimes` (seconds) or `etime` ([[dd-]hh:]mm:ss)."""
    text = raw.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    days = 0
    if "-" in text:
        day_s, text = text.split("-", 1)
        if not day_s.isdigit():
            return None
        days = int(day_s)
    parts = text.split(":")
    if len(parts) == 2 and all(p.isdigit() for p in parts):
        hours, mins, secs = 0, int(parts[0]), int(parts[1])
    elif len(parts) == 3 and all(p.isdigit() for p in parts):
        hours, mins, secs = int(parts[0]), int(parts[1]), int(parts[2])
    else:
        return None
    return days * 86400 + hours * 3600 + mins * 60 + secs


def _kill_stale_continue_procs(
    real_oc: str,
    session_ids: Sequence[str],
    runner: RunnerFn = run_cmd,
    platform: Optional[str] = None,
) -> None:
    is_windows = (platform == "windows") if platform is not None else (os.name == "nt")
    base = os.path.basename(real_oc)
    sid_set = set(session_ids)

    if is_windows:
        ps_script = (
            "Get-CimInstance Win32_Process | "
            "Where-Object { $_.CommandLine -and $_.CommandLine -match '\\brun\\b' -and $_.CommandLine.TrimEnd() -match 'continue$' } | "
            "ForEach-Object { "
            "$age = if ($_.CreationDate) { [int]((Get-Date) - $_.CreationDate).TotalSeconds } else { 0 }; "
            "\"{0}`t{1}`t{2}\" -f $_.ProcessId, $age, $_.CommandLine "
            "}"
        )
        try:
            rc, out, _, run_err = _call_runner(
                runner,
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                timeout=5.0,
            )
        except Exception:
            return
        if run_err or rc != 0 or not out:
            return
        my_pid = os.getpid()
        base_l = base.lower()
        for line in out.splitlines():
            parts = line.split("\t", 2)
            if len(parts) < 3 or not parts[0].strip().isdigit():
                continue
            pid = int(parts[0].strip())
            if pid == my_pid:
                continue
            try:
                age = int(parts[1].strip())
            except ValueError:
                age = 0
            args = parts[2]
            if base_l not in args.lower():
                continue
            if " run " not in f" {args} " or not args.rstrip().endswith("continue"):
                continue
            if age > _CONTINUE_MAX_AGE_SECONDS or any(s in args for s in sid_set):
                try:
                    _call_runner(runner, ["taskkill", "/PID", str(pid), "/F"], timeout=5.0)
                except Exception:
                    pass
        return

    rc, out, _, run_err = _call_runner(runner, ["ps", "-eo", "pid=,etimes=,args="], timeout=5.0)
    if run_err or rc != 0 or not out:
        # macOS BSD ps does not support `etimes`; fall back to `etime`.
        rc, out, _, run_err = _call_runner(runner, ["ps", "-eo", "pid=,etime=,args="], timeout=5.0)
    if run_err or rc != 0 or not out:
        return
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        age = _parse_ps_elapsed(parts[1])
        if age is None:
            continue
        pid, args = int(parts[0]), parts[2]
        if pid == os.getpid():
            continue
        if " run " not in f" {args} " or not args.rstrip().endswith("continue") or base not in args:
            continue
        if age > _CONTINUE_MAX_AGE_SECONDS or any(s in args for s in sid_set):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass


def resume_stuck_chats(
    paths: Paths,
    proxy_host: str = "127.0.0.1",
    proxy_port: int = 40000,
    *,
    env: Optional[Mapping[str, str]] = None,
    runner: RunnerFn = run_cmd,
    connector: Optional[ConnectorFn] = None,
    popen_fn: Optional[Callable[..., Any]] = None,
    max_age_s: int = _STUCK_LOOKBACK_SECONDS,
    now: Optional[float] = None,
) -> int:
    """Clear rate-limit lockouts and send 'continue' to stuck OpenCode sessions."""
    clear_opencode_drafts(paths.home, paths=paths)
    real_oc = find_real_opencode_binary(paths, env=env)
    if not real_oc:
        return 0
    sessions = find_stuck_sessions(paths.opencode_db_file, max_age_s=max_age_s, now=now)
    if not sessions:
        return 0

    proc_env = dict(os.environ if env is None else env)
    # Prefer openhop's own proxy if listening, else WARP proxy.
    proxy_url = f"http://{proxy_host}:{proxy_port}"
    if check_proxy_port("127.0.0.1", 41987, timeout=0.25, connector=connector):
        proxy_url = "http://127.0.0.1:41987"
    for k in ("ALL_PROXY", "all_proxy"):
        proc_env.pop(k, None)
    for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        proc_env[k] = proxy_url
    proc_env["NO_PROXY"] = proc_env["no_proxy"] = "127.0.0.1,localhost,::1"

    _kill_stale_continue_procs(
        real_oc,
        [sid for sid, _ in sessions],
        runner=runner,
        platform=paths.platform,
    )

    spawn = popen_fn or subprocess.Popen
    resumed = 0
    for sid, cwd in sessions:
        kwargs: Dict[str, Any] = {
            "env": proc_env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if cwd:
            kwargs["cwd"] = cwd
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
                subprocess, "DETACHED_PROCESS", 0
            )
        else:
            kwargs["start_new_session"] = True
        try:
            spawn([real_oc, "run", "--session", sid, "continue"], **kwargs)
            resumed += 1
        except OSError:
            continue
    return resumed


# ---------------------------------------------------------------------------
# Native verified hop engine
# ---------------------------------------------------------------------------


def _call_runner(runner: RunnerFn, argv: Sequence[str], timeout: float) -> Tuple[Optional[int], str, str, Optional[str]]:
    try:
        return runner(list(argv), timeout=timeout)
    except TypeError:
        return runner(list(argv))


def _record_wall_and_action(state: Dict[str, Any], now_i: int) -> str:
    """Update re-wall tracking in guard state; returns 'pause', 'hunt', or 'normal'."""
    backoff_until = int(state.get("backoff_until", 0) or 0)
    if backoff_until and now_i >= backoff_until:
        state["backoff_until"] = 0
        state["failed_hops"] = 0
    if now_i < int(state.get("backoff_until", 0) or 0):
        return "pause"
    last_ok = int(state.get("last_ok_hop", 0) or 0)
    if last_ok and (now_i - last_ok) <= _REWALL_SECONDS:
        if int(state.get("hop_counted", 0) or 0) != last_ok:
            state["hop_counted"] = last_ok
            state["failed_hops"] = int(state.get("failed_hops", 0) or 0) + 1
    elif last_ok:
        state["failed_hops"] = 0
    if int(state.get("failed_hops", 0) or 0) >= _FAILED_HOPS_MAX:
        state["backoff_until"] = now_i + _BACKOFF_PAUSE_SECONDS
        return "pause"
    return "hunt" if int(state.get("failed_hops", 0) or 0) > 0 else "normal"


def run_native_hop(
    *,
    paths: Paths,
    warp_cli: Optional[Path] = None,
    hop_bin: Optional[Path] = None,
    proxy_host: str = "127.0.0.1",
    proxy_port: int = 40000,
    max_retries: int = 5,
    backoff_base: float = 1.0,
    backoff_cap: float = 10.0,
    connect_timeout: float = 18.0,
    poll_step: float = 0.5,
    verify_opencode: bool = True,
    auto_resume: bool = True,
    burn_pre_ip: bool = False,
    reset_time_utc: str = "01:05",
    runner: RunnerFn = run_cmd,
    connector: Optional[ConnectorFn] = None,
    egress_fetcher: Optional[EgressFetcherFn] = None,
    opencode_fetcher: Optional[OpencodeFetcherFn] = None,
    popen_fn: Optional[Callable[..., Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    wall_clock: Callable[[], float] = time.time,
    jitter_fn: Optional[Callable[[float], float]] = None,
    env: Optional[Mapping[str, str]] = None,
    on_verified_success: Optional[Callable[[Any], None]] = None,
    pool: Optional[Any] = None,
    backend_name: Optional[str] = None,
):
    """Execute a fast, MASQUE-enforcing, verified egress IP rotation.

    When a multi-endpoint ``pool`` (or a non-WARP ``backend_name``) is supplied,
    switches to the next healthy non-burnt endpoint immediately before falling
    back to sequential WARP re-registration.

    Returns ``sethop.heal.VerifiedHopResult``.
    """
    from .heal import VerifiedHopResult

    t0 = clock()
    now_wall = wall_clock()
    jitter = jitter_fn or (lambda base: random.uniform(0.0, min(0.5, base * 0.15)))
    state_file = paths.guard_state_file
    state = load_guard_state(state_file)
    prune_burnt(state, now=now_wall)

    if pool is not None:
        pool_backends = pool.backends
        is_multi = len(pool_backends) > 1
        target_non_warp = bool(backend_name and backend_name != "warp")
        if is_multi or target_non_warp:
            cur_backend = pool.active()
            pre_ip = cur_backend.health.egress_ip if cur_backend is not None else ""
            if burn_pre_ip and cur_backend is not None and pre_ip:
                pool.mark_burnt(cur_backend.name, pre_ip)
                burn_ip(state, pre_ip, reset_time_utc=reset_time_utc, now=now_wall)
            chosen = pool.switch_next(prefer_name=backend_name)
            if chosen is not None and chosen.kind != "warp":
                res = chosen.probe_egress(timeout=3.0) if egress_fetcher is None else probe_egress_ip(
                    proxy_host, proxy_port, via_proxy=True, timeout=3.0, fetcher=egress_fetcher
                )
                post_ip = res.ip
                is_b = bool(post_ip and is_burnt(state, post_ip, now=now_wall))
                ok_switch = bool(post_ip and not is_b)
                if ok_switch:
                    state["current"] = post_ip
                    state["hops"] = int(state.get("hops", 0) or 0) + 1
                    state["last_hop"] = int(wall_clock())
                    state["last_ok_hop"] = int(wall_clock())
                    save_guard_state(state_file, state)
                result = VerifiedHopResult(
                    ok=ok_switch,
                    attempts=1,
                    duration_s=clock() - t0,
                    pre_ip=pre_ip,
                    post_ip=post_ip,
                    burnt=is_b,
                    error="" if ok_switch else ("egress IP is burnt" if is_b else f"backend {chosen.name} unreachable"),
                    colo=res.colo,
                )
                if ok_switch and on_verified_success is not None:
                    on_verified_success(result)
                return result

    pre = probe_egress_ip(proxy_host, proxy_port, via_proxy=True, timeout=3.0, fetcher=egress_fetcher)
    pre_ip = pre.ip
    if burn_pre_ip and pre_ip:
        burn_ip(state, pre_ip, reset_time_utc=reset_time_utc, now=now_wall)

    keeper_stopped = False
    max_attempts = max(1, int(max_retries))
    attempts = 0
    last_post_ip = ""
    last_colo = ""
    last_burnt = False
    last_error = ""
    opencode_ok = False
    recycled_burnt = False
    saw_burnt_count = 0
    attempt_count_for_burnt = 0

    def _run_one_attempt() -> Tuple[bool, str, str, bool, bool, str]:
        """Return (ok, post_ip, colo, is_burnt_flag, oc_ok, err)."""
        if paths.platform == "windows" and hop_bin is not None:
            rc, out, err_o, run_err = _call_runner(runner, [str(hop_bin), "--hop"], timeout=60.0)
            if run_err or rc != 0:
                detail = run_err or (err_o.strip() or out.strip() or f"exit {rc}").splitlines()[0]
                return False, "", "", False, False, detail
        elif warp_cli is not None:
            warp_cmd(warp_cli, ("disconnect",), timeout=10.0, runner=runner)
            warp_cmd(warp_cli, ("registration", "delete"), timeout=10.0, runner=runner)
            reg_ok = False
            reg_delays = (1.5, 3.0, 5.0)
            for idx in range(3):
                rc, _, err_o, run_err = warp_cmd(warp_cli, ("registration", "new"), timeout=15.0, runner=runner)
                if not run_err and rc == 0:
                    reg_ok = True
                    break
                if idx < 2:
                    sleep_fn(reg_delays[idx])
            if not reg_ok:
                return False, "", "", False, False, "WARP registration failed"
            warp_cmd(warp_cli, ("tunnel", "protocol", "set", "MASQUE"), timeout=10.0, runner=runner)
            warp_cmd(warp_cli, ("mode", "proxy"), timeout=10.0, runner=runner)
            warp_cmd(warp_cli, ("proxy", "port", str(proxy_port)), timeout=10.0, runner=runner)
            rc_c, out_c, err_c, run_err_c = warp_cmd(warp_cli, ("connect",), timeout=15.0, runner=runner)
            if run_err_c or rc_c not in (0, None):
                detail = run_err_c or (err_c.strip() or out_c.strip() or f"exit {rc_c}").splitlines()[0]
                return False, "", "", False, False, f"connect failed: {detail}"
        elif hop_bin is not None:
            argv = [str(hop_bin), "--hop"] if paths.platform == "windows" else [str(hop_bin)]
            rc, out, err_o, run_err = _call_runner(runner, argv, timeout=60.0)
            if run_err or rc != 0:
                detail = run_err or (err_o.strip() or out.strip() or f"exit {rc}").splitlines()[0]
                return False, "", "", False, False, detail
        else:
            return False, "", "", False, False, "neither warp-cli nor hop binary found"

        # Fast readiness polling: port -> trace -> fresh/non-burnt check -> opencode.ai HTTPS
        poll_deadline = clock() + max(1.0, float(connect_timeout))
        step = max(0.05, float(poll_step))
        got_ip = ""
        got_colo = ""
        last_poll_err = "proxy readiness timed out"

        while True:
            if check_proxy_port(proxy_host, proxy_port, timeout=0.35, connector=connector):
                eg = probe_egress_ip(
                    proxy_host,
                    proxy_port,
                    via_proxy=True,
                    timeout=3.0,
                    fetcher=egress_fetcher,
                )
                if eg.ip and eg.warp_flag in ("on", "plus", ""):
                    got_ip = eg.ip
                    got_colo = eg.colo
                    if pre_ip and got_ip == pre_ip:
                        return False, got_ip, got_colo, False, False, f"egress IP unchanged ({got_ip})"
                    if is_burnt(state, got_ip, now=wall_clock()):
                        return False, got_ip, got_colo, True, False, f"post-hop IP {got_ip} is in burnt set"
                    if not verify_opencode:
                        return True, got_ip, got_colo, False, False, ""
                    oc_ok, oc_code, _, oc_err = probe_opencode_ready(
                        proxy_host,
                        proxy_port,
                        timeout=5.0,
                        opencode_fetcher=opencode_fetcher,
                    )
                    if oc_ok:
                        return True, got_ip, got_colo, False, True, ""
                    last_poll_err = f"opencode.ai not ready ({oc_err or oc_code or 'error'})"
                else:
                    last_poll_err = "post-hop egress IP unavailable"
            else:
                last_poll_err = f"proxy :{proxy_port} not listening"

            if clock() >= poll_deadline:
                break
            sleep_fn(step)

        return False, got_ip, got_colo, False, False, last_poll_err

    try:
        if paths.platform == "linux" and warp_cli is not None:
            _call_runner(runner, ["systemctl", "--user", "stop", "warp-taskbar.service"], timeout=5.0)
            rc_k, _, _, err_k = _call_runner(
                runner,
                ["sudo", "-n", "systemctl", "stop", "opencode-unlimited-keeper.service"],
                timeout=10.0,
            )
            keeper_stopped = not err_k and rc_k == 0

        for attempt in range(1, max_attempts + 1):
            attempts = attempt
            ok, post_ip, colo, burnt_flag, oc_ok, err = _run_one_attempt()
            last_post_ip = post_ip
            last_colo = colo
            last_burnt = burnt_flag
            last_error = err
            opencode_ok = oc_ok
            if ok:
                break
            if burnt_flag:
                saw_burnt_count += 1
            attempt_count_for_burnt += 1
            if attempt < max_attempts:
                base_delay = min(backoff_base * (1.5 ** (attempt - 1)), backoff_cap)
                sleep_fn(base_delay + jitter(base_delay))

        # If every single failed attempt returned a burnt IP, recycle oldest once and retry.
        if not (last_post_ip and not last_error) and saw_burnt_count == attempt_count_for_burnt and saw_burnt_count > 0:
            recycled = recycle_oldest(state)
            if recycled is not None:
                recycled_burnt = True
                attempts += 1
                ok, post_ip, colo, burnt_flag, oc_ok, err = _run_one_attempt()
                last_post_ip = post_ip
                last_colo = colo
                last_burnt = burnt_flag
                last_error = err
                opencode_ok = oc_ok
    finally:
        if keeper_stopped:
            _call_runner(
                runner,
                ["sudo", "-n", "systemctl", "start", "opencode-unlimited-keeper.service"],
                timeout=10.0,
            )

    success = bool(last_post_ip) and not last_error
    now_done = int(wall_clock())
    if success:
        state["last_hop"] = now_done
        state["last_ok_hop"] = now_done
        state["current"] = last_post_ip
        state["hops"] = int(state.get("hops", 0) or 0) + 1
        save_guard_state(state_file, state)

        resumed = 0
        if auto_resume:
            resumed = resume_stuck_chats(
                paths,
                proxy_host=proxy_host,
                proxy_port=proxy_port,
                env=env,
                runner=runner,
                connector=connector,
                popen_fn=popen_fn,
                now=wall_clock(),
            )
        else:
            clear_opencode_drafts(paths.home, paths=paths)

        result = VerifiedHopResult(
            ok=True,
            attempts=attempts,
            duration_s=clock() - t0,
            pre_ip=pre_ip,
            post_ip=last_post_ip,
            burnt=False,
            error="",
            colo=last_colo,
            opencode_ok=opencode_ok,
            resumed_sessions=resumed,
            recycled_burnt=recycled_burnt,
        )
        if on_verified_success is not None:
            on_verified_success(result)
        return result

    state["last_hop"] = now_done
    save_guard_state(state_file, state)
    return VerifiedHopResult(
        ok=False,
        attempts=attempts,
        duration_s=clock() - t0,
        pre_ip=pre_ip,
        post_ip=last_post_ip,
        burnt=last_burnt,
        error=last_error or "hop verification failed",
        colo=last_colo,
        opencode_ok=opencode_ok,
        resumed_sessions=0,
        recycled_burnt=recycled_burnt,
    )


# ---------------------------------------------------------------------------
# Fast Native Guard daemon
# ---------------------------------------------------------------------------


class NativeGuard:
    """Fast 1.5s quota-log watcher + MASQUE self-healer + native hop engine."""

    def __init__(
        self,
        paths: Paths,
        config: Optional[ConfigResult] = None,
        *,
        runner: RunnerFn = run_cmd,
        connector: Optional[ConnectorFn] = None,
        egress_fetcher: Optional[EgressFetcherFn] = None,
        opencode_fetcher: Optional[OpencodeFetcherFn] = None,
        popen_fn: Optional[Callable[..., Any]] = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.paths = paths
        self.config = config or load_config(paths=paths)
        self.runner = runner
        self.connector = connector
        self.egress_fetcher = egress_fetcher
        self.opencode_fetcher = opencode_fetcher
        self.popen_fn = popen_fn
        self._clock = clock
        self._wall_clock = wall_clock
        self._sleep = sleep_fn
        self._stop = threading.Event()

        if bool(self.config.get("proxy", "enabled", False)):
            self.proxy_host = str(self.config.get("proxy", "listen_host", "127.0.0.1"))
            self.proxy_port = int(self.config.get("proxy", "listen_port", 41987))
        else:
            self.proxy_host = str(self.config.get("collector", "proxy_host", "127.0.0.1"))
            self.proxy_port = int(self.config.get("collector", "proxy_port", 40000))
        self.poll_interval = max(0.5, float(self.config.get("router", "poll_interval", 1.5)))
        self.cooldown_s = int(self.config.get("router", "cooldown_seconds", 45))
        self.hunt_gap_s = int(self.config.get("router", "hunt_gap_seconds", 5))
        self.connect_timeout = float(self.config.get("router", "connect_timeout", 18.0))
        self.verify_opencode = bool(self.config.get("router", "verify_opencode", True))
        self.auto_resume = bool(self.config.get("router", "auto_resume", True))
        self.reset_time_utc = str(self.config.get("quota", "reset_time_utc", "01:05"))

        self.scanner = LogScanner(
            patterns=self.config.get("quota", "patterns"),
            seed_bytes=0,  # Start at tail; don't replay historical quota hits
        )
        self.history = HistoryStore(
            path=self.paths.history_file,
            enabled=bool(self.config.get("history", "enabled", True)),
            max_bytes=int(self.config.get("history", "max_bytes", 10 * 1024 * 1024)),
            max_files=int(self.config.get("history", "max_files", 5)),
            retention_days=int(self.config.get("history", "retention_days", 30)),
            writable=True,
            clock=self._wall_clock,
        )
        self._last_drift_check = 0.0

    def _heal_drift_if_needed(self) -> None:
        from .collector import Snapshot
        from .heal import HealConfig, HealEngine, HealPolicy

        now = self._clock()
        if (now - self._last_drift_check) < max(10.0, self.poll_interval * 5):
            return
        self._last_drift_check = now
        if not bool(self.config.get("heal", "enabled", True)):
            return
        resolved = resolve_runtime_paths(self.paths)
        if not resolved.warp_cli and not (resolved.openhop_exe and resolved.openhop_exe.exists()):
            return
        proxy_open = check_proxy_port(self.proxy_host, self.proxy_port, timeout=0.35, connector=self.connector)
        if proxy_open:
            return
        policy = HealPolicy(HealConfig.from_mapping(self.config.data.get("heal")), clock=self._clock)
        policy.config.proxy_down_samples = 1
        snap = Snapshot(
            platform=self.paths.platform,
            mode="unlimited",
            proxy_host=self.proxy_host,
            proxy_port=self.proxy_port,
            proxy_open=False,
            warp_status="disconnected",
        )
        engine = HealEngine(
            policy,
            platform=self.paths.platform,
            warp_cli=resolved.warp_cli,
            openhop_exe=resolved.openhop_exe,
            launchd_plist=self.paths.launchd_plist,
            proxy_port=self.proxy_port,
            runner=self.runner,
            audit_fn=lambda a, r, d: self.history.append("heal_attempt", {"action": a, "result": r, "detail": d}),
        )
        for dec in policy.evaluate(snap, now=now):
            if not dec.suppressed:
                engine.execute_decision(dec)

    def tick(self) -> Dict[str, Any]:
        """Run one scan + heal + hop iteration. Returns summary dict."""
        try:
            return self._tick_inner()
        except (OSError, sqlite3.Error, ValueError) as exc:
            return {"action": "error", "events": 0, "error": str(exc)}

    def _tick_inner(self) -> Dict[str, Any]:
        resolved = resolve_runtime_paths(self.paths)
        log_dirs: List[Path] = []
        if resolved.opencode_log_dir is not None:
            log_dirs.append(resolved.opencode_log_dir)
        for d in self.paths.opencode_log_dirs:
            if d not in log_dirs:
                log_dirs.append(d)
        log_res = self.scanner.scan(log_dirs)
        # Skip initial seed events on startup so historical hits don't trigger immediate hops.
        events = [] if log_res.seeded else log_res.events
        if not events:
            self._heal_drift_if_needed()
            return {"action": "idle", "events": 0}

        for ev in events:
            self.history.append("quota_hit", ev.to_dict())

        state = load_guard_state(self.paths.guard_state_file)
        now_i = int(self._wall_clock())
        wall_action = _record_wall_and_action(state, now_i)
        save_guard_state(self.paths.guard_state_file, state)
        if wall_action == "pause":
            return {"action": "paused", "events": len(events)}

        age = now_i - int(state.get("last_hop", 0) or 0)
        needed_gap = self.hunt_gap_s if wall_action == "hunt" else self.cooldown_s
        if age < needed_gap:
            return {"action": "cooldown", "events": len(events), "remaining_s": needed_gap - age}

        res = run_native_hop(
            paths=self.paths,
            warp_cli=resolved.warp_cli,
            hop_bin=resolved.hop_bin,
            proxy_host=self.proxy_host,
            proxy_port=self.proxy_port,
            max_retries=int(self.config.get("heal", "hop_max_retries", 5)),
            backoff_base=float(self.config.get("heal", "hop_backoff_base", 1.0)),
            backoff_cap=float(self.config.get("heal", "hop_backoff_cap", 10.0)),
            connect_timeout=self.connect_timeout,
            verify_opencode=self.verify_opencode,
            auto_resume=self.auto_resume,
            burn_pre_ip=True,
            reset_time_utc=self.reset_time_utc,
            runner=self.runner,
            connector=self.connector,
            egress_fetcher=self.egress_fetcher,
            opencode_fetcher=self.opencode_fetcher,
            popen_fn=self.popen_fn,
            sleep_fn=self._sleep,
            clock=self._clock,
            wall_clock=self._wall_clock,
        )
        self.history.append(
            "hop",
            {
                "ok": res.ok,
                "duration_s": round(res.duration_s, 3),
                "attempts": res.attempts,
                "pre_ip": res.pre_ip,
                "post_ip": res.post_ip,
                "colo": res.colo,
                "verified": res.ok,
                "opencode_ok": res.opencode_ok,
                "resumed_sessions": res.resumed_sessions,
                "burnt": res.burnt,
                "recycled_burnt": res.recycled_burnt,
                "error": res.error,
                "source": "native_guard",
            },
        )
        return {"action": "hopped" if res.ok else "hop_failed", "events": len(events), "result": res.to_dict()}

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> int:
        meta = {
            "pid": os.getpid(),
            "started_at": datetime.now(tz=timezone.utc).replace(microsecond=0).isoformat(),
            "poll_interval": self.poll_interval,
        }
        _write_pid_state(self.paths.guard_daemon_file, meta)

        def _handle_sig(signum: int, frame: object) -> None:
            self.stop()

        prev_int = signal.getsignal(signal.SIGINT)
        prev_term = signal.getsignal(signal.SIGTERM) if hasattr(signal, "SIGTERM") else None
        prev_break = signal.getsignal(signal.SIGBREAK) if hasattr(signal, "SIGBREAK") else None
        try:
            signal.signal(signal.SIGINT, _handle_sig)
            if hasattr(signal, "SIGTERM"):
                signal.signal(signal.SIGTERM, _handle_sig)
            if hasattr(signal, "SIGBREAK"):
                signal.signal(signal.SIGBREAK, _handle_sig)
        except (ValueError, OSError):
            pass

        try:
            # Seed scanner tail immediately.
            self.tick()
            while not self._stop.wait(self.poll_interval):
                try:
                    self.tick()
                except Exception:
                    pass
        finally:
            _remove_pid_state(self.paths.guard_daemon_file, expected_pid=os.getpid())
            try:
                signal.signal(signal.SIGINT, prev_int)
                if prev_term is not None and hasattr(signal, "SIGTERM"):
                    signal.signal(signal.SIGTERM, prev_term)
                if prev_break is not None and hasattr(signal, "SIGBREAK"):
                    signal.signal(signal.SIGBREAK, prev_break)
            except (ValueError, OSError):
                pass
        return 0


def guard_daemon_status(paths: Paths) -> Dict[str, Any]:
    meta = _read_json_file(paths.guard_daemon_file)
    if not meta:
        return {"running": False, "pid": None, "started_at": None}
    try:
        pid = int(meta.get("pid") or 0)
    except (ValueError, TypeError):
        pid = 0
    if not _is_pid_alive(pid):
        try:
            paths.guard_daemon_file.unlink()
        except OSError:
            pass
        return {"running": False, "pid": None, "started_at": None}
    return {
        "running": True,
        "pid": pid,
        "started_at": meta.get("started_at"),
        "poll_interval": meta.get("poll_interval"),
    }


def start_guard_daemon(
    paths: Paths,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    st = guard_daemon_status(paths)
    if st["running"]:
        return 0, st
    args = ["-m", "sethop", "guard", "start", "--foreground"]
    if config_path is not None:
        args.extend(["--config", str(config_path)])
    if profile:
        args.extend(["--profile", profile])
    log_path = paths.state_dir / "guard.log"
    try:
        proc = spawn_detached_python(args, log_path)
    except OSError as exc:
        return 1, {"running": False, "error": str(exc)}

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        st = guard_daemon_status(paths)
        if st["running"]:
            return 0, st
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    return 1, {"running": False, "error": "native guard failed to start", "log_file": str(log_path)}


def stop_guard_daemon(paths: Paths) -> Tuple[int, str]:
    st = guard_daemon_status(paths)
    if not st["running"]:
        return 0, "Native guard is not running"
    pid = int(st["pid"])
    if os.name == "nt":
        run_cmd(["taskkill", "/PID", str(pid), "/F"], timeout=10.0)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and _is_pid_alive(pid):
        time.sleep(0.1)
    try:
        paths.guard_daemon_file.unlink()
    except OSError:
        pass
    return 0, f"Stopped native guard (PID {pid})"


__all__ = [
    "BurntPool",
    "NativeGuard",
    "OpencodeFetcherFn",
    "burn_ip",
    "clear_opencode_drafts",
    "default_guard_state",
    "find_real_opencode_binary",
    "find_stuck_sessions",
    "guard_daemon_status",
    "is_burnt",
    "load_guard_state",
    "prefix_key",
    "probe_opencode_ready",
    "prune_burnt",
    "recycle_oldest",
    "resume_stuck_chats",
    "run_native_hop",
    "save_guard_state",
    "start_guard_daemon",
    "stop_guard_daemon",
]
