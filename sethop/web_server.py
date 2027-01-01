"""Local-only authenticated HTTP + SSE web dashboard server for sethop.

Uses only the Python standard library (zero external dependencies) and reuses
the exact same Collector, HistoryStore, Diagnostics, Report, Heal, and Notify
core as the terminal dashboard.

Security invariants:
- Binds to 127.0.0.1:9190 by default (never publicly exposed unless requested).
- Requires a per-session random auth token on all /api/* routes (header or
  HttpOnly SameSite=Strict cookie set via initial /?token=... redirect).
- Validates Origin on POST requests to block cross-site request forgery.
- Never stores or logs sudo passwords or webhook secrets.
"""

from __future__ import annotations

import collections
import hmac
import http.cookies
import http.server
import json
import os
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from . import __version__
from .collector import Collector, Snapshot
from .config import ConfigResult, load_config
from .core import launchd_load, launchd_unload
from .diagnostics import run_diagnostics
from .errors import SethopError, is_client_disconnect, translate_os_error
from .heal import HealConfig, HealEngine, HealPolicy, run_verified_hop
from .history import compute_stats
from .metrics import parse_bind_address
from .notify import Notifier, NotifyConfig
from .paths import Paths
from .probes import check_proxy_port, warp_cmd
from .report import build_report
from .router import (
    guard_daemon_status,
    run_native_hop,
    start_guard_daemon,
    stop_guard_daemon,
)
from .usage import UsageTracker
from .util import (
    atomic_write_text,
    is_pid_alive as _is_pid_alive,
    is_sudo_incorrect_password,
    is_sudo_password_required,
    read_pid_state,
    remove_pid_state,
    run_cmd,
    run_cmd_stdin,
    spawn_detached_python,
    write_pid_state,
)

DEFAULT_WEB_HOST = "127.0.0.1"
DEFAULT_WEB_PORT = 9190
MAX_POST_BODY_BYTES = 65536
WEB_DIR = Path(__file__).resolve().parent / "web"


class _ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        exc = __import__("sys").exc_info()[1]
        if exc is not None and is_client_disconnect(exc):
            return
        super().handle_error(request, client_address)

_STATIC_TYPES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def _load_or_create_web_token(paths: Paths) -> str:
    """Persist a per-user loopback auth token so browser tabs survive restarts."""
    token_file = paths.state_dir / "web.token"
    try:
        if token_file.is_file():
            existing = token_file.read_text(encoding="utf-8").strip()
            if len(existing) >= 16:
                return existing
    except OSError:
        pass
    tok = secrets.token_urlsafe(24)
    try:
        atomic_write_text(
            token_file,
            tok + "\n",
            mode=0o600 if os.name != "nt" else None,
        )
    except OSError:
        pass
    return tok


class WebDashboardState:
    """Thread-safe controller backing the local web dashboard HTTP/SSE endpoints."""

    def __init__(
        self,
        collector: Collector,
        *,
        config: Optional[ConfigResult] = None,
        refresh_interval: Optional[float] = None,
        token: Optional[str] = None,
        stdin_runner=run_cmd_stdin,
    ) -> None:
        self.collector = collector
        self.paths: Paths = collector.paths
        self.platform: str = self.paths.platform
        self.config: ConfigResult = config or collector.config
        self.token: str = token if token is not None else _load_or_create_web_token(self.paths)
        self.stdin_runner = stdin_runner

        cfg_refresh = float(self.config.get("collector", "refresh_interval", 2.0))
        self.refresh_interval = max(1.0, min(30.0, float(refresh_interval if refresh_interval is not None else cfg_refresh)))
        self.proxy_host = str(self.config.get("collector", "proxy_host", "127.0.0.1"))
        self.proxy_port = int(self.config.get("collector", "proxy_port", 40000))

        self.lock = threading.RLock()
        self._action_lock = threading.Lock()
        self._update_cond = threading.Condition()
        self._version_seq = 0

        self.paused = False
        self.busy_action: Optional[str] = None
        self.status_message = ""
        self.status_level = "info"
        self.activity: Deque[Dict[str, str]] = collections.deque(maxlen=200)
        self.last_command: Optional[Dict[str, Any]] = None
        self.diagnostics_data: Optional[Dict[str, Any]] = None
        self.theme: str = str(self.config.get("ui", "theme", "dark"))

        # Pending masked sudo retry state (never stores plaintext password).
        self._sudo_prompt: Optional[Dict[str, Any]] = None
        self._sudo_retry_fn: Optional[Callable[[], None]] = None

        self.notifier = Notifier(
            NotifyConfig.from_mapping(self.config.data.get("notifications")),
            platform=self.platform,
            audit_fn=lambda e, c, d: self.collector.history.append(
                "notification", {"event": e, "channel": c, "detail": d}
            ),
        )
        self.heal_policy = HealPolicy(HealConfig.from_mapping(self.config.data.get("heal")))
        resolved = self.collector.resolved_paths()
        self.heal_engine = HealEngine(
            self.heal_policy,
            platform=self.platform,
            warp_cli=resolved.warp_cli,
            openhop_exe=resolved.openhop_exe,
            launchd_plist=self.paths.launchd_plist,
            proxy_port=self.proxy_port,
            runner=self.collector.runner,
            audit_fn=self.collector.record_heal_action,
            notify_fn=lambda ev, title, msg: self.notifier.enqueue(ev, title, msg),
            action_lock=self._action_lock,
        )
        self.usage_tracker = UsageTracker(
            self.paths,
            history_store=self.collector.history,
            config=self.config,
            ttl_seconds=10.0,
        )

        self.add_activity("info", f"Web dashboard ready ({self.platform})")

    def _notify_change(self) -> None:
        with self._update_cond:
            self._version_seq += 1
            self._update_cond.notify_all()

    def wait_for_change(self, last_seq: int, timeout: float = 10.0) -> int:
        with self._update_cond:
            if self._version_seq == last_seq:
                self._update_cond.wait(timeout=timeout)
            return self._version_seq

    def add_activity(self, level: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.activity.append({"timestamp": ts, "level": level, "message": message})
        self._notify_change()

    def set_status(self, message: str, level: str = "info") -> None:
        with self.lock:
            self.status_message = message
            self.status_level = level
        self._notify_change()

    def _record_command(
        self,
        title: str,
        command: str,
        rc: Optional[int],
        output: str,
        duration_s: float,
    ) -> Dict[str, Any]:
        entry = {
            "title": title,
            "command": command,
            "returncode": rc,
            "output": output or "(no output)",
            "duration_s": round(duration_s, 3),
            "timestamp": datetime.now().strftime("%H:%M:%S"),
        }
        with self.lock:
            self.last_command = entry
        self._notify_change()
        return entry

    def stats_data(self) -> Dict[str, Any]:
        events = self.collector.history.read_events()
        reset_utc = str(self.config.get("quota", "reset_time_utc", "01:05"))
        return compute_stats(events, reset_time_utc=reset_utc)

    def usage_data(self, days: int = 7) -> Dict[str, Any]:
        return self.usage_tracker.get(days=days)

    def snapshot_payload(self) -> Dict[str, Any]:
        snap: Optional[Snapshot] = self.collector.last_snapshot
        snap_dict = snap.to_dict() if snap is not None else None
        guard_status = guard_daemon_status(self.paths)
        with self.lock:
            return {
                "sethop_version": __version__,
                "seq": self._version_seq,
                "snapshot": snap_dict,
                "guard_daemon": guard_status,
                "paused": self.paused,
                "busy_action": self.busy_action,
                "status_message": self.status_message,
                "status_level": self.status_level,
                "activity": list(reversed(list(self.activity)))[:60],
                "last_command": self.last_command,
                "diagnostics": self.diagnostics_data,
                "sudo_prompt": dict(self._sudo_prompt) if self._sudo_prompt else None,
                "theme": self.theme,
                "heal_enabled": bool(self.heal_policy.config.enabled),
                "refresh_interval": self.refresh_interval,
            }

    def logs_payload(self, tab: str = "activity", query: str = "") -> Dict[str, Any]:
        q = query.strip().lower()
        if tab == "opencode":
            lines = list(self.collector.log_tail_lines)
            if q:
                matches = [ln for ln in lines if q in ln.lower()]
            else:
                matches = lines
            return {
                "tab": "opencode",
                "file": str(self.collector.opencode_log_file) if self.collector.opencode_log_file else "",
                "total": len(lines),
                "match_count": len(matches) if q else len(lines),
                "lines": matches[-300:],
            }
        with self.lock:
            entries = list(reversed(list(self.activity)))
        if q:
            matches_e = [
                e for e in entries if q in e["message"].lower() or q in e["level"].lower()
            ]
        else:
            matches_e = entries
        return {
            "tab": "activity",
            "total": len(entries),
            "match_count": len(matches_e) if q else len(entries),
            "entries": matches_e[:200],
        }

    def refresh_now(self, force_egress: bool = False) -> Snapshot:
        snap = self.collector.refresh(force_egress=force_egress)
        if not self.collector.read_only and self.heal_policy.config.enabled:
            decisions = self.heal_policy.evaluate(
                snap, paused=self.paused, manual_busy=bool(self.busy_action)
            )
            for dec in decisions:
                if not dec.suppressed:
                    threading.Thread(
                        target=self.heal_engine.execute_decision,
                        args=(dec,),
                        daemon=True,
                    ).start()
        self._notify_change()
        return snap

    # ------------------------------------------------------------ sudo prompt
    def _request_sudo(self, reason: str, retry_fn: Callable[[], None], error: str = "", attempts_left: int = 3) -> None:
        with self.lock:
            self._sudo_prompt = {
                "title": "Sudo password required",
                "reason": reason,
                "error": error,
                "attempts_left": max(1, attempts_left),
            }
            self._sudo_retry_fn = retry_fn
        self._notify_change()

    def cancel_sudo(self) -> Dict[str, Any]:
        with self.lock:
            self._sudo_prompt = None
            self._sudo_retry_fn = None
        self.set_status("Password prompt cancelled", "info")
        return {"ok": True}

    def submit_sudo(self, password: str) -> Dict[str, Any]:
        with self.lock:
            prompt = dict(self._sudo_prompt) if self._sudo_prompt else None
            retry_fn = self._sudo_retry_fn
        if prompt is None or retry_fn is None:
            return {"ok": False, "error": "no sudo prompt active"}

        pw_local = password
        try:
            rc, out, err, run_err = self.stdin_runner(
                ["sudo", "-S", "-p", "", "-v"],
                pw_local + "\n",
                timeout=15.0,
            )
        finally:
            pw_local = ""

        if rc == 0 and not run_err:
            with self.lock:
                self._sudo_prompt = None
                self._sudo_retry_fn = None
            self.add_activity("ok", "Administrator authentication succeeded")
            self.set_status("Authenticated — retrying action", "ok")
            threading.Thread(target=retry_fn, daemon=True).start()
            return {"ok": True, "retry_queued": True}

        attempts_left = int(prompt.get("attempts_left", 1))
        if is_sudo_incorrect_password(rc, out, err) and attempts_left > 1:
            self._request_sudo(
                str(prompt.get("reason", "")),
                retry_fn,
                error="Incorrect password — try again",
                attempts_left=attempts_left - 1,
            )
            return {"ok": False, "error": "Incorrect password — try again", "attempts_left": attempts_left - 1}

        detail = run_err or (err.strip() or out.strip() or f"exit {rc}").splitlines()[0]
        with self.lock:
            self._sudo_prompt = None
            self._sudo_retry_fn = None
        self.add_activity("error", f"Sudo authentication failed ({detail})")
        self.set_status(f"Sudo failed: {detail[:60]}", "error")
        return {"ok": False, "error": detail}

    # ---------------------------------------------------------------- actions
    def _run_async(self, label: str, fn: Callable[[], None]) -> Tuple[bool, str]:
        with self.lock:
            if self.busy_action:
                return False, f"Busy: {self.busy_action} is still running"
            self.busy_action = label
        self.set_status(f"{label}…", "info")

        def _worker() -> None:
            acquired = self._action_lock.acquire(blocking=True, timeout=5.0)
            try:
                fn()
            except Exception as exc:
                self.add_activity("error", f"{label} error: {exc}")
                self.set_status(f"{label} failed: {exc}", "error")
            finally:
                if acquired:
                    self._action_lock.release()
                with self.lock:
                    self.busy_action = None
                self._notify_change()

        threading.Thread(target=_worker, daemon=True).start()
        return True, f"started: {label}"

    def trigger_action(self, name: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[bool, Dict[str, Any]]:
        data = payload or {}
        if name == "pause":
            with self.lock:
                self.paused = not self.paused
                state = "paused" if self.paused else "resumed"
            self.add_activity("info", f"Auto-refresh {state}")
            self.set_status(f"Auto-refresh {state}", "info")
            return True, {"ok": True, "paused": self.paused}

        if name == "refresh":
            ok, msg = self._run_async("Refreshing status", lambda: self.refresh_now(force_egress=True))
            return ok, {"ok": ok, "message": msg}

        if name == "hop":
            return self._action_hop()
        if name == "doctor":
            return self._action_doctor()
        if name == "diagnostics":
            return self._action_diagnostics()
        if name == "toggle":
            return self._action_toggle()
        if name == "connect":
            return self._action_connect()
        if name == "disconnect":
            return self._action_disconnect()
        if name == "fix_proxy":
            return self._action_fix_proxy()
        if name == "start_services":
            return self._action_start_services()
        if name == "stop_services":
            return self._action_stop_services()
        if name == "guard_start":
            return self._action_guard_start()
        if name == "guard_stop":
            return self._action_guard_stop()
        if name == "desktop_enable":
            return self._action_desktop("enable")
        if name == "desktop_disable":
            return self._action_desktop("disable")
        if name == "desktop_launch":
            return self._action_desktop("launch")
        if name == "desktop_restart":
            return self._action_desktop("restart")
        if name == "theme":
            chosen = str(data.get("theme", "dark")).lower()
            if chosen in ("dark", "light", "high-contrast", "mono"):
                with self.lock:
                    self.theme = chosen
                self._notify_change()
                return True, {"ok": True, "theme": chosen}
            return False, {"ok": False, "error": "invalid theme"}
        return False, {"ok": False, "error": f"unknown action: {name}"}

    def _action_hop(self) -> Tuple[bool, Dict[str, Any]]:
        resolved = self.collector.resolved_paths()
        use_native = bool(self.config.get("router", "native_hop", True)) and (
            resolved.warp_cli is not None and resolved.warp_cli.exists() and self.platform != "windows"
        )
        hop_bin = resolved.hop_bin
        if not use_native and (not hop_bin or not hop_bin.exists()):
            msg = "opencode-unlimited-hop not found — run installer first" if self.platform != "windows" else "openhop.exe not found"
            self.add_activity("error", msg)
            return False, {"ok": False, "error": msg}

        def task() -> None:
            heal_cfg = self.heal_policy.config
            verified_recorded = False

            def _on_success(vres) -> None:
                nonlocal verified_recorded
                verified_recorded = True
                self.collector.record_hop(
                    ok=True,
                    duration_s=vres.duration_s,
                    attempts=vres.attempts,
                    pre_ip=vres.pre_ip,
                    post_ip=vres.post_ip,
                    verified=True,
                )

            if use_native:
                res = run_native_hop(
                    paths=self.paths,
                    warp_cli=resolved.warp_cli,
                    hop_bin=hop_bin,
                    proxy_host=self.proxy_host,
                    proxy_port=self.proxy_port,
                    max_retries=heal_cfg.hop_max_retries,
                    backoff_base=heal_cfg.hop_backoff_base,
                    backoff_cap=heal_cfg.hop_backoff_cap,
                    connect_timeout=float(self.config.get("router", "connect_timeout", 18.0)),
                    verify_opencode=bool(self.config.get("router", "verify_opencode", True)),
                    auto_resume=bool(self.config.get("router", "auto_resume", True)),
                    reset_time_utc=str(self.config.get("quota", "reset_time_utc", "01:05")),
                    runner=self.collector.runner,
                    connector=self.collector.connector,
                    egress_fetcher=self.collector.egress_fetcher,
                    on_verified_success=_on_success,
                )
                cmd_label = "sethop native hop"
            else:
                res = run_verified_hop(
                    platform=self.platform,
                    hop_bin=hop_bin,  # type: ignore[arg-type]
                    proxy_host=self.proxy_host,
                    proxy_port=self.proxy_port,
                    guard_state_file=self.paths.guard_state_file,
                    max_retries=heal_cfg.hop_max_retries,
                    backoff_base=heal_cfg.hop_backoff_base,
                    backoff_cap=heal_cfg.hop_backoff_cap,
                    runner=self.collector.runner,
                    egress_fetcher=self.collector.egress_fetcher,
                    on_verified_success=_on_success,
                )
                cmd_label = str(hop_bin)

            self.collector.invalidate_settings_cache()
            lines = [
                f"ok: {res.ok}",
                f"attempts: {res.attempts}",
                f"duration: {res.duration_s:.1f}s",
                f"pre_ip: {res.pre_ip or '—'}",
                f"post_ip: {res.post_ip or '—'}",
            ]
            if res.colo:
                lines.append(f"colo: {res.colo}")
            if res.opencode_ok:
                lines.append("opencode.ai: reachable")
            if res.resumed_sessions:
                lines.append(f"resumed_sessions: {res.resumed_sessions}")
            if res.recycled_burnt:
                lines.append("recycled_burnt: true")
            if res.error:
                lines.append(f"error: {res.error}")
            self._record_command("Hop (verified IP rotation)", cmd_label, 0 if res.ok else 1, "\n".join(lines), res.duration_s)
            if res.ok:
                if not verified_recorded:
                    self.collector.record_hop(ok=True, duration_s=res.duration_s, attempts=res.attempts, pre_ip=res.pre_ip, post_ip=res.post_ip, verified=True)
                extra = f" · {res.colo}" if res.colo else ""
                if res.resumed_sessions:
                    extra += f" · resumed {res.resumed_sessions}"
                self.add_activity("ok", f"Hop verified ({res.post_ip}{extra}) in {res.duration_s:.1f}s")
                self.set_status(f"Hop verified: {res.post_ip}{extra}", "ok")
            else:
                self.collector.record_hop(ok=False, duration_s=res.duration_s, attempts=res.attempts, pre_ip=res.pre_ip, post_ip=res.post_ip, verified=False, burnt=res.burnt, error=res.error)
                self.notifier.enqueue("hop_failed", "sethop: hop failed", res.error or "verification failed")
                self.add_activity("error", f"Hop failed ({res.error})")
                self.set_status(f"Hop failed: {res.error}", "error")
            self.refresh_now(force_egress=True)

        ok, msg = self._run_async("Hopping to verified new IP", task)
        return ok, {"ok": ok, "message": msg}

    def _action_doctor(self) -> Tuple[bool, Dict[str, Any]]:
        doctor_bin = self.collector.resolved_paths().doctor_bin
        if not doctor_bin or not doctor_bin.exists():
            msg = "opencode-unlimited-doctor not found — run installer first" if self.platform != "windows" else "openhop.exe not found"
            return False, {"ok": False, "error": msg}

        def task() -> None:
            argv = [str(doctor_bin), "--doctor"] if self.platform == "windows" else [str(doctor_bin)]
            t0 = time.monotonic()
            rc, out, err, run_err = self.collector.runner(argv, timeout=45.0)
            dur = time.monotonic() - t0
            body = "\n".join(p for p in (out.rstrip(), err.rstrip(), f"Error: {run_err}" if run_err else "") if p)
            self._record_command("Health check (doctor)", " ".join(argv), rc, body, dur)
            lvl = "ok" if rc == 0 else "error"
            self.add_activity(lvl, f"Doctor finished (exit {rc}) in {dur:.1f}s")
            self.set_status(f"Doctor finished (exit {rc})", lvl)

        ok, msg = self._run_async("Running doctor", task)
        return ok, {"ok": ok, "message": msg}

    def _action_diagnostics(self, allow_sudo_retry: bool = True) -> Tuple[bool, Dict[str, Any]]:
        def task() -> None:
            snap = self.collector.last_snapshot
            warp_mode = snap.warp_mode if snap is not None else ""
            data = run_diagnostics(
                self.paths,
                proxy_host=self.proxy_host,
                proxy_port=self.proxy_port,
                timeout=float(self.config.get("diagnostics", "timeout", 10.0)),
                endpoint_samples=int(self.config.get("diagnostics", "endpoint_samples", 3)),
                runner=self.collector.runner,
                fetcher=self.collector.egress_fetcher,
                warp_mode=warp_mode,
            )
            with self.lock:
                self.diagnostics_data = data
            if allow_sudo_retry and self.platform != "windows":
                for check in data.get("checks", []):
                    if isinstance(check, dict) and check.get("name") == "firewall":
                        cdata = check.get("data") if isinstance(check.get("data"), dict) else {}
                        if any(isinstance(v, dict) and v.get("state") == "permission_denied" for v in cdata.values()):
                            self._request_sudo(
                                "sudo firewall check",
                                lambda: self._action_diagnostics(allow_sudo_retry=False),
                            )
                            return
            overall = str(data.get("overall", "unknown"))
            lvl = "ok" if overall == "ok" else ("warn" if overall == "warn" else "error")
            self.add_activity(lvl, f"Diagnostics finished: {overall}")
            self.set_status(f"Diagnostics: {overall}", lvl)

        ok, msg = self._run_async("Running diagnostics", task)
        return ok, {"ok": ok, "message": msg}

    def _action_toggle(self, allow_sudo_retry: bool = True) -> Tuple[bool, Dict[str, Any]]:
        script = self.collector.resolved_paths().toggle_script
        if not script or not script.exists():
            msg = "toggle script not found" if self.platform != "windows" else "toggle.ps1 not found"
            return False, {"ok": False, "error": msg}
        cur_mode = self.collector.last_snapshot.mode if self.collector.last_snapshot else self.collector.mode
        target = "account" if cur_mode == "unlimited" else "unlimited"

        def task() -> None:
            argv = ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script), target] if self.platform == "windows" else ["bash", str(script), target]
            t0 = time.monotonic()
            rc, out, err, run_err = self.collector.runner(argv, timeout=90.0)
            dur = time.monotonic() - t0
            if rc != 0 and self.platform != "windows" and allow_sudo_retry and is_sudo_password_required(rc, out, err, run_err):
                self._request_sudo(f"Switch mode to {target}", lambda: self._action_toggle(allow_sudo_retry=False))
                return
            body = "\n".join(p for p in (out.rstrip(), err.rstrip(), f"Error: {run_err}" if run_err else "") if p)
            self._record_command(f"Toggle mode → {target}", " ".join(argv), rc, body, dur)
            if rc == 0 and not run_err:
                self.add_activity("ok", f"Switched mode to {target} ({dur:.1f}s)")
                self.set_status(f"Mode switched to {target}", "ok")
            else:
                self.add_activity("error", f"Mode toggle failed (exit {rc})")
                self.set_status(f"Mode toggle failed (exit {rc})", "error")
            self.collector.invalidate_paths_cache()
            self.collector.invalidate_settings_cache()
            self.refresh_now(force_egress=True)

        ok, msg = self._run_async(f"Switching to {target} mode", task)
        return ok, {"ok": ok, "message": msg}

    def _action_connect(self) -> Tuple[bool, Dict[str, Any]]:
        warp_cli = self.collector.resolved_paths().warp_cli
        if not warp_cli or not warp_cli.exists():
            return False, {"ok": False, "error": "warp-cli not installed"}

        def task() -> None:
            t0 = time.monotonic()
            rc, out, err, run_err = warp_cmd(warp_cli, ("connect",), timeout=20.0, runner=self.collector.runner)
            self._record_command("WARP connect", f"{warp_cli} --accept-tos connect", rc, out or err or run_err or "", time.monotonic() - t0)
            self.add_activity("ok" if rc == 0 else "error", "WARP connect requested" if rc == 0 else f"WARP connect failed: {err or run_err or rc}")
            self.collector.invalidate_settings_cache()
            self.refresh_now(force_egress=True)

        ok, msg = self._run_async("Connecting WARP", task)
        return ok, {"ok": ok, "message": msg}

    def _action_disconnect(self) -> Tuple[bool, Dict[str, Any]]:
        warp_cli = self.collector.resolved_paths().warp_cli
        if not warp_cli or not warp_cli.exists():
            return False, {"ok": False, "error": "warp-cli not installed"}

        def task() -> None:
            t0 = time.monotonic()
            rc, out, err, run_err = warp_cmd(warp_cli, ("disconnect",), timeout=20.0, runner=self.collector.runner)
            self._record_command("WARP disconnect", f"{warp_cli} --accept-tos disconnect", rc, out or err or run_err or "", time.monotonic() - t0)
            self.add_activity("ok" if rc == 0 else "error", "WARP disconnected" if rc == 0 else f"WARP disconnect failed: {err or run_err or rc}")
            self.collector.invalidate_settings_cache()
            self.refresh_now(force_egress=False)

        ok, msg = self._run_async("Disconnecting WARP", task)
        return ok, {"ok": ok, "message": msg}

    def _action_fix_proxy(self, allow_sudo_retry: bool = True) -> Tuple[bool, Dict[str, Any]]:
        warp_cli = self.collector.resolved_paths().warp_cli
        if not warp_cli or not warp_cli.exists():
            return False, {"ok": False, "error": "warp-cli not installed"}

        def task() -> None:
            t0 = time.monotonic()
            logs: List[str] = []
            errors = 0
            needs_pw = False
            if self.platform == "linux":
                rc, out, err, run_err = self.collector.runner(["systemctl", "--user", "stop", "warp-taskbar.service"], timeout=5.0)
                logs.append("warp-taskbar.service: stopped" if rc == 0 else f"warp-taskbar.service: skipped")
            for label, args, timeout in (
                ("protocol MASQUE", ("tunnel", "protocol", "set", "MASQUE"), 10.0),
                ("mode proxy", ("mode", "proxy"), 10.0),
                (f"proxy port {self.proxy_port}", ("proxy", "port", str(self.proxy_port)), 10.0),
                ("connect", ("connect",), 15.0),
            ):
                rc, out, err, run_err = warp_cmd(warp_cli, args, timeout=timeout, runner=self.collector.runner)
                if rc == 0 and not run_err:
                    logs.append(f"{label}: ok")
                elif self.platform != "windows" and allow_sudo_retry and is_sudo_password_required(rc, out, err, run_err):
                    needs_pw = True
                    break
                else:
                    errors += 1
                    logs.append(f"{label}: failed ({run_err or err.strip() or rc})")
            if needs_pw:
                self._request_sudo(f"Fix WARP proxy (:{self.proxy_port})", lambda: self._action_fix_proxy(allow_sudo_retry=False))
                return
            listening = False
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if check_proxy_port(self.proxy_host, self.proxy_port, timeout=0.35, connector=self.collector.connector):
                    listening = True
                    break
                time.sleep(0.5)
            logs.append(f"port {self.proxy_port}: listening" if listening else f"port {self.proxy_port}: not listening after 10s")
            if not listening:
                errors += 1
            self._record_command("Fix WARP proxy", f"warp-cli MASQUE + proxy :{self.proxy_port}", 0 if errors == 0 else 1, "\n".join(logs), time.monotonic() - t0)
            self.collector.invalidate_settings_cache()
            self.add_activity("ok" if errors == 0 else "error", f"WARP proxy ready on :{self.proxy_port}" if errors == 0 else logs[-1])
            self.set_status(f"WARP proxy ready on :{self.proxy_port}" if errors == 0 else "Fix proxy failed", "ok" if errors == 0 else "error")
            self.refresh_now(force_egress=True)

        ok, msg = self._run_async(f"Fixing WARP proxy (:{self.proxy_port})", task)
        return ok, {"ok": ok, "message": msg}

    def _action_start_services(self, allow_sudo_retry: bool = True) -> Tuple[bool, Dict[str, Any]]:
        def task() -> None:
            t0 = time.monotonic()
            logs: List[str] = []
            errors = 0
            needs_pw = False
            if self.platform == "linux":
                rc, out, err, run_err = self.collector.runner(["sudo", "-n", "systemctl", "start", "opencode-unlimited-keeper.service"], timeout=15.0)
                if rc == 0 and not run_err:
                    logs.append("keeper: started")
                elif allow_sudo_retry and is_sudo_password_required(rc, out, err, run_err):
                    needs_pw = True
                else:
                    errors += 1
                    logs.append(f"keeper: failed ({run_err or err.strip() or rc})")
                if not needs_pw:
                    rc_g, _, err_g, run_err_g = self.collector.runner(["systemctl", "--user", "start", "opencode-unlimited-guard.service"], timeout=15.0)
                    logs.append("guard: started" if rc_g == 0 and not run_err_g else f"guard: failed ({run_err_g or err_g.strip() or rc_g})")
                    if rc_g != 0 or run_err_g:
                        errors += 1
            elif self.platform == "macos":
                ok_ld, msg = launchd_load(self.paths, runner=self.collector.runner)
                if not ok_ld and allow_sudo_retry and is_sudo_password_required(1, "", msg, None):
                    needs_pw = True
                else:
                    logs.append(msg)
                    if not ok_ld:
                        errors += 1
            elif self.platform == "windows":
                exe = self.collector.resolved_paths().openhop_exe
                if exe and exe.exists():
                    try:
                        subprocess.Popen([str(exe), "--tray"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        logs.append(f"Launched {exe} --tray")
                    except OSError as exc:
                        errors += 1
                        logs.append(str(exc))
                else:
                    errors += 1
                    logs.append("openhop.exe not found — run installers\\install.ps1 first")
            if needs_pw:
                reason = "sudo launchctl bootstrap opencode-unlimited.plist" if self.platform == "macos" else "sudo systemctl start opencode-unlimited-keeper.service"
                self._request_sudo(reason, lambda: self._action_start_services(allow_sudo_retry=False))
                return
            self._record_command("Start services", "start openhop services", 0 if errors == 0 else 1, "\n".join(logs), time.monotonic() - t0)
            self.add_activity("ok" if errors == 0 else "error", logs[0] if logs else "Services started")
            self.set_status("Services started" if errors == 0 else "Service start failed", "ok" if errors == 0 else "error")
            self.refresh_now(force_egress=True)

        ok, msg = self._run_async("Starting services", task)
        return ok, {"ok": ok, "message": msg}

    def _action_stop_services(self, allow_sudo_retry: bool = True) -> Tuple[bool, Dict[str, Any]]:
        def task() -> None:
            t0 = time.monotonic()
            logs: List[str] = []
            errors = 0
            needs_pw = False
            if self.platform == "linux":
                rc_g, _, err_g, run_err_g = self.collector.runner(["systemctl", "--user", "stop", "opencode-unlimited-guard.service"], timeout=15.0)
                logs.append("guard: stopped" if rc_g == 0 and not run_err_g else f"guard: failed ({run_err_g or err_g.strip() or rc_g})")
                if rc_g != 0 or run_err_g:
                    errors += 1
                rc, out, err, run_err = self.collector.runner(["sudo", "-n", "systemctl", "stop", "opencode-unlimited-keeper.service"], timeout=15.0)
                if rc == 0 and not run_err:
                    logs.append("keeper: stopped")
                elif allow_sudo_retry and is_sudo_password_required(rc, out, err, run_err):
                    needs_pw = True
                else:
                    errors += 1
                    logs.append(f"keeper: failed ({run_err or err.strip() or rc})")
            elif self.platform == "macos":
                ok_ld, msg = launchd_unload(self.paths, runner=self.collector.runner)
                if not ok_ld and allow_sudo_retry and is_sudo_password_required(1, "", msg, None):
                    needs_pw = True
                else:
                    logs.append(msg)
                    if not ok_ld:
                        errors += 1
            elif self.platform == "windows":
                rc, _, err, run_err = self.collector.runner(["taskkill", "/F", "/IM", "openhop.exe"], timeout=10.0)
                if rc != 0 or run_err:
                    errors += 1
                    detail = run_err or err.strip() or f"exit {rc}"
                    if "access is denied" in detail.lower():
                        detail += " (re-run as Administrator to stop an elevated process)"
                    logs.append(detail)
                else:
                    logs.append("openhop.exe stopped")
            if needs_pw:
                reason = "sudo launchctl bootout opencode-unlimited.plist" if self.platform == "macos" else "sudo systemctl stop opencode-unlimited-keeper.service"
                self._request_sudo(reason, lambda: self._action_stop_services(allow_sudo_retry=False))
                return
            self._record_command("Stop services", "stop openhop services", 0 if errors == 0 else 1, "\n".join(logs), time.monotonic() - t0)
            self.add_activity("ok" if errors == 0 else "error", logs[0] if logs else "Services stopped")
            self.set_status("Services stopped" if errors == 0 else "Service stop failed", "ok" if errors == 0 else "error")
            self.refresh_now(force_egress=False)

        ok, msg = self._run_async("Stopping services", task)
        return ok, {"ok": ok, "message": msg}

    def _action_guard_start(self) -> Tuple[bool, Dict[str, Any]]:
        def task() -> None:
            t0 = time.monotonic()
            cfg_path = self.config.source_path if self.config.source_exists else None
            rc, st = start_guard_daemon(
                self.paths,
                config_path=cfg_path,
                profile=self.config.profile,
            )
            dur = time.monotonic() - t0
            body = json.dumps(st, indent=2, sort_keys=True)
            self._record_command("Start native guard", "sethop guard start", rc, body, dur)
            if rc == 0 and st.get("running"):
                pid = st.get("pid")
                self.add_activity("ok", f"Native guard running (PID {pid})")
                self.set_status(f"Native guard running (PID {pid})", "ok")
            else:
                detail = str(st.get("error") or f"exit {rc}")
                self.add_activity("error", f"Native guard start failed: {detail}")
                self.set_status(f"Guard start failed: {detail}", "error")
            self._notify_change()

        ok, msg = self._run_async("Starting native guard", task)
        return ok, {"ok": ok, "message": msg}

    def _action_guard_stop(self) -> Tuple[bool, Dict[str, Any]]:
        def task() -> None:
            t0 = time.monotonic()
            rc, msg_out = stop_guard_daemon(self.paths)
            dur = time.monotonic() - t0
            self._record_command("Stop native guard", "sethop guard stop", rc, msg_out, dur)
            lvl = "ok" if rc == 0 else "error"
            self.add_activity(lvl, msg_out)
            self.set_status(msg_out, lvl)
            self._notify_change()

        ok, msg = self._run_async("Stopping native guard", task)
        return ok, {"ok": ok, "message": msg}

    def _action_desktop(self, sub_action: str) -> Tuple[bool, Dict[str, Any]]:
        from .desktop import disable_desktop, enable_desktop, launch_desktop, restart_desktop
        from .manifest import load_manifest, save_manifest

        label_map = {
            "enable": "Enabling Desktop routing",
            "disable": "Disabling Desktop routing",
            "launch": "Launching OpenCode Desktop",
            "restart": "Restarting OpenCode Desktop",
        }

        def task() -> None:
            t0 = time.monotonic()
            manifest = load_manifest(self.paths)
            if sub_action == "enable":
                proxy_url = str(self.config.get("router", "proxy_url", "") or "").strip() or None
                install_cmds = bool(self.config.get("desktop", "install_commands", True))
                ok_d, msg_out = enable_desktop(
                    self.paths,
                    manifest,
                    proxy_url=proxy_url,
                    install_commands=install_cmds,
                    runner=self.collector.runner,
                    config=self.config,
                )
                if ok_d:
                    save_manifest(self.paths, manifest)
            elif sub_action == "disable":
                ok_d, msg_out = disable_desktop(
                    self.paths,
                    manifest,
                    keep_commands=True,
                    runner=self.collector.runner,
                )
                if ok_d:
                    save_manifest(self.paths, manifest)
            elif sub_action == "launch":
                ok_d, msg_out = launch_desktop(
                    self.paths,
                    runner=self.collector.runner,
                    config=self.config,
                )
            else:
                ok_d, msg_out = restart_desktop(
                    self.paths,
                    runner=self.collector.runner,
                    config=self.config,
                )
            dur = time.monotonic() - t0
            self._record_command(f"Desktop {sub_action}", f"sethop desktop {sub_action}", 0 if ok_d else 1, msg_out, dur)
            lvl = "ok" if ok_d else "error"
            self.add_activity(lvl, msg_out)
            self.set_status(msg_out, lvl)
            self.refresh_now(force_egress=False)

        ok, msg = self._run_async(label_map.get(sub_action, "Desktop action"), task)
        return ok, {"ok": ok, "message": msg}

    def close(self) -> None:
        self.notifier.close()


class WebDashboardServer:
    """Loopback-first HTTP + SSE server exposing the pixel-cyber web dashboard."""

    def __init__(
        self,
        state: WebDashboardState,
        host: str = DEFAULT_WEB_HOST,
        port: int = DEFAULT_WEB_PORT,
    ) -> None:
        self.state = state
        self.host = host
        self.port = port
        self._stop_event = threading.Event()
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._refresh_thread: Optional[threading.Thread] = None
        self._server_thread: Optional[threading.Thread] = None

    @property
    def bound_address(self) -> Tuple[str, int]:
        if self._server is not None:
            addr = self._server.server_address
            return str(addr[0]), int(addr[1])
        return self.host, self.port

    @property
    def launch_url(self) -> str:
        host, port = self.bound_address
        return f"http://{host}:{port}/?token={self.state.token}"

    def _make_handler(self):
        parent = self
        state = self.state

        class Handler(http.server.BaseHTTPRequestHandler):
            def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
                body = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(body)
                except OSError as exc:
                    if is_client_disconnect(exc):
                        return
                    raise

            def _read_json_body(self) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, str, str]]]:
                raw_len = self.headers.get("Content-Length")
                if raw_len is None or not raw_len.strip():
                    return {}, None
                try:
                    length = int(raw_len.strip())
                except ValueError:
                    return None, (400, "E_BAD_CONTENT_LENGTH", "invalid Content-Length header")
                if length < 0:
                    return None, (400, "E_BAD_CONTENT_LENGTH", "negative Content-Length header")
                if length > MAX_POST_BODY_BYTES:
                    return None, (413, "E_PAYLOAD_TOO_LARGE", f"request body exceeds {MAX_POST_BODY_BYTES} bytes")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8")) if raw else {}
                except (ValueError, UnicodeDecodeError):
                    return None, (400, "E_INVALID_JSON", "invalid json")
                if not isinstance(data, dict):
                    return None, (400, "E_INVALID_JSON", "json body must be an object")
                return data, None

            def _cookie_token(self) -> str:
                raw_cookie = self.headers.get("Cookie", "")
                if not raw_cookie:
                    return ""
                jar = http.cookies.SimpleCookie()
                try:
                    jar.load(raw_cookie)
                except http.cookies.CookieError:
                    return ""
                morsel = jar.get("sethop_token")
                return morsel.value if morsel else ""

            def _authorized(self, query: Dict[str, List[str]]) -> bool:
                tok = (
                    self.headers.get("X-Sethop-Token", "")
                    or self._cookie_token()
                    or (query.get("token", [""])[0] if "token" in query else "")
                )
                return bool(tok) and hmac.compare_digest(tok, state.token)

            def _same_origin_ok(self) -> bool:
                origin = self.headers.get("Origin", "")
                if not origin:
                    return True
                parsed = urllib.parse.urlsplit(origin)
                bound_host, bound_port = parent.bound_address
                allowed = {
                    f"{bound_host}:{bound_port}",
                    f"localhost:{bound_port}",
                    f"127.0.0.1:{bound_port}",
                }
                return parsed.netloc in allowed

            def do_GET(self) -> None:  # noqa: N802
                try:
                    self._handle_get()
                except OSError as exc:
                    if is_client_disconnect(exc):
                        return
                    self._send_json(500, {"ok": False, "code": "E_INTERNAL", "error": "internal server error"})
                except (SethopError, ValueError) as exc:
                    code = getattr(exc, "code", "E_VALIDATION")
                    self._send_json(400, {"ok": False, "code": code, "error": str(exc)})
                except Exception:
                    self._send_json(500, {"ok": False, "code": "E_INTERNAL", "error": "internal server error"})

            def _handle_get(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)

                # Initial token exchange sets HttpOnly SameSite=Strict cookie and redirects cleanly.
                if path == "/" and "token" in query:
                    supplied = query["token"][0]
                    if hmac.compare_digest(supplied, state.token):
                        self.send_response(302)
                        self.send_header("Set-Cookie", f"sethop_token={state.token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000")
                        self.send_header("Location", "/")
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        return
                    self._send_json(401, {"ok": False, "error": "invalid token"})
                    return

                # Static assets
                if path in _STATIC_TYPES:
                    filename, ctype = _STATIC_TYPES[path]
                    asset = WEB_DIR / filename
                    if not asset.is_file():
                        self._send_json(404, {"ok": False, "error": "asset missing"})
                        return
                    body = asset.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("X-Frame-Options", "DENY")
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if path == "/api/health":
                    self._send_json(200, {"ok": True, "pid": os.getpid(), "version": __version__})
                    return

                if not self._authorized(query):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return

                if path == "/api/snapshot":
                    self._send_json(200, state.snapshot_payload())
                elif path == "/api/stats":
                    self._send_json(200, state.stats_data())
                elif path == "/api/usage":
                    try:
                        days = int(query.get("days", ["7"])[0])
                    except ValueError:
                        days = 7
                    self._send_json(200, state.usage_data(days=days))
                elif path == "/api/logs":
                    tab = query.get("tab", ["activity"])[0]
                    q = query.get("q", [""])[0]
                    self._send_json(200, state.logs_payload(tab=tab, query=q))
                elif path == "/api/diagnostics":
                    self._send_json(200, {"diagnostics": state.diagnostics_data})
                elif path == "/api/report/download":
                    ip_mode = query.get("redact_ips", ["partial"])[0]
                    if ip_mode not in ("none", "partial", "full"):
                        ip_mode = "partial"
                    with tempfile.TemporaryDirectory() as td:
                        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                        out_zip = Path(td) / f"sethop-report-{stamp}.zip"
                        snap = state.collector.last_snapshot.to_dict() if state.collector.last_snapshot else None
                        build_report(
                            state.paths,
                            output_path=out_zip,
                            config=state.config,
                            snapshot=snap,
                            diagnostics_data=state.diagnostics_data,
                            include_logs=True,
                            redact_ips=ip_mode,
                        )
                        body = out_zip.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Content-Disposition", f'attachment; filename="sethop-report-{stamp}.zip"')
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(body)
                elif path == "/api/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    last_seq = -1
                    try:
                        while not parent._stop_event.is_set():
                            payload = state.snapshot_payload()
                            last_seq = int(payload["seq"])
                            chunk = f"event: snapshot\ndata: {json.dumps(payload, sort_keys=True)}\n\n".encode("utf-8")
                            self.wfile.write(chunk)
                            self.wfile.flush()
                            new_seq = state.wait_for_change(last_seq, timeout=10.0)
                            if new_seq == last_seq:
                                self.wfile.write(b": ping\n\n")
                                self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        return
                else:
                    self._send_json(404, {"ok": False, "error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                try:
                    self._handle_post()
                except OSError as exc:
                    if is_client_disconnect(exc):
                        return
                    self._send_json(500, {"ok": False, "code": "E_INTERNAL", "error": "internal server error"})
                except (SethopError, ValueError) as exc:
                    code = getattr(exc, "code", "E_VALIDATION")
                    self._send_json(400, {"ok": False, "code": code, "error": str(exc)})
                except Exception:
                    self._send_json(500, {"ok": False, "code": "E_INTERNAL", "error": "internal server error"})

            def _handle_post(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)
                if not self._same_origin_ok():
                    self._send_json(403, {"ok": False, "code": "E_ORIGIN", "error": "cross-origin request blocked"})
                    return
                if not self._authorized(query):
                    self._send_json(401, {"ok": False, "code": "E_UNAUTHORIZED", "error": "unauthorized"})
                    return

                data, body_err = self._read_json_body()
                if body_err is not None:
                    status_code, err_code, err_msg = body_err
                    self._send_json(status_code, {"ok": False, "code": err_code, "error": err_msg})
                    return
                assert data is not None

                if path == "/api/action/sudo_auth":
                    pw = str(data.get("password", ""))
                    res = state.submit_sudo(pw)
                    pw = ""
                    self._send_json(200 if res.get("ok") else 400, res)
                    return
                if path == "/api/action/sudo_cancel":
                    self._send_json(200, state.cancel_sudo())
                    return
                if path == "/api/action/shutdown":
                    self._send_json(200, {"ok": True, "stopping": True})
                    threading.Timer(0.15, parent.stop).start()
                    return
                if path.startswith("/api/action/"):
                    action_name = path[len("/api/action/") :]
                    ok, res = state.trigger_action(action_name, data)
                    self._send_json(200 if ok else 409, res)
                    return
                self._send_json(404, {"ok": False, "error": "not found"})

            def log_message(self, format: str, *args: object) -> None:
                return

        return Handler

    def start(self, background: bool = False) -> None:
        self._stop_event.clear()
        self.state.refresh_now(force_egress=True)
        try:
            self._server = _ReusableThreadingHTTPServer((self.host, self.port), self._make_handler())
        except OSError as exc:
            raise translate_os_error(exc, f"web dashboard bind {self.host}:{self.port}") from exc

        def _bg_refresh() -> None:
            while not self._stop_event.wait(self.state.refresh_interval):
                if self.state.paused:
                    continue
                try:
                    self.state.refresh_now(force_egress=False)
                except Exception:
                    pass

        self._refresh_thread = threading.Thread(target=_bg_refresh, daemon=True)
        self._refresh_thread.start()
        if background:
            self._server_thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._server_thread.start()
            return
        try:
            self._server.serve_forever()
        finally:
            self.stop()

    def stop(self) -> None:
        self._stop_event.set()
        self.state._notify_change()
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass


def _write_web_state(paths: Paths, meta: Dict[str, Any]) -> None:
    write_pid_state(paths.web_state_file, meta)


def _read_web_state(paths: Paths) -> Optional[Dict[str, Any]]:
    return read_pid_state(paths.web_state_file)


def _remove_web_state(paths: Paths, expected_pid: Optional[int] = None) -> None:
    remove_pid_state(paths.web_state_file, expected_pid=expected_pid)


def web_daemon_status(paths: Paths) -> Dict[str, Any]:
    """Inspect whether a detached web dashboard server is currently alive."""
    meta = _read_web_state(paths)
    if not meta:
        return {
            "running": False,
            "pid": None,
            "host": None,
            "port": None,
            "url": None,
            "log_file": str(paths.web_log_file),
        }
    pid = int(meta.get("pid") or 0)
    host = str(meta.get("host") or DEFAULT_WEB_HOST)
    port = int(meta.get("port") or DEFAULT_WEB_PORT)
    url = str(meta.get("url") or "")
    alive = _is_pid_alive(pid)
    listening = alive and check_proxy_port(host, port, timeout=0.4)
    if not alive or not listening:
        _remove_web_state(paths, expected_pid=pid if pid > 0 else None)
        return {
            "running": False,
            "pid": None,
            "host": None,
            "port": None,
            "url": None,
            "log_file": str(paths.web_log_file),
        }
    return {
        "running": True,
        "pid": pid,
        "host": host,
        "port": port,
        "url": url,
        "token": meta.get("token"),
        "started_at": meta.get("started_at"),
        "log_file": str(meta.get("log_file") or paths.web_log_file),
    }


def _tail_text(path: Path, max_lines: int = 12) -> str:
    if not path.is_file():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:])
    except OSError:
        return ""


def start_web_daemon(
    paths: Paths,
    *,
    bind: Optional[str] = None,
    refresh_interval: Optional[float] = None,
    open_browser: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
    theme: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Start the web dashboard detached in the background, or reuse if already running."""
    bind_spec = bind or f"{DEFAULT_WEB_HOST}:{DEFAULT_WEB_PORT}"
    req_host, req_port = parse_bind_address(bind_spec)
    existing = web_daemon_status(paths)
    if existing["running"]:
        existing_host = existing.get("host")
        existing_port = existing.get("port")
        if bind is not None and req_port not in (0, existing_port):
            existing["warning"] = (
                f"Web dashboard is already running on {existing_host}:{existing_port} "
                f"(requested {req_host}:{req_port}); reusing existing instance. "
                "Stop it first to change bind address."
            )
        if open_browser and existing.get("url"):
            try:
                webbrowser.open(str(existing["url"]))
            except Exception:
                pass
        existing["reused"] = True
        return 0, existing

    args: List[str] = ["-m", "sethop", "web", "start", "--foreground", "--bind", bind_spec]
    if config_path is not None:
        args.extend(["--config", str(config_path)])
    if profile:
        args.extend(["--profile", profile])
    if refresh_interval is not None:
        args.extend(["--refresh", str(refresh_interval)])
    if theme:
        args.extend(["--theme", theme])

    log_path = paths.web_log_file
    pkg_root = Path(__file__).resolve().parent.parent
    try:
        proc = spawn_detached_python(args, log_path, add_pkg_root=pkg_root)
    except OSError as exc:
        return 1, {"running": False, "error": str(exc)}

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        st = web_daemon_status(paths)
        if st["running"] and st.get("url"):
            if open_browser:
                try:
                    webbrowser.open(str(st["url"]))
                except Exception:
                    pass
            st["reused"] = False
            return 0, st
        if proc.poll() is not None:
            tail = _tail_text(log_path)
            return 1, {
                "running": False,
                "error": tail or f"web server exited with code {proc.returncode}",
                "log_file": str(log_path),
            }
        time.sleep(0.1)

    tail = _tail_text(log_path)
    return 1, {
        "running": False,
        "error": tail or "timed out waiting for web server to listen",
        "log_file": str(log_path),
    }


def stop_web_daemon(paths: Paths) -> Tuple[int, str]:
    """Stop a running detached web dashboard gracefully, falling back to SIGTERM/taskkill."""
    meta = _read_web_state(paths)
    if not meta:
        return 0, "Web dashboard is not running"

    pid = int(meta.get("pid") or 0)
    host = str(meta.get("host") or DEFAULT_WEB_HOST)
    port = int(meta.get("port") or DEFAULT_WEB_PORT)
    token = str(meta.get("token") or "")

    if not _is_pid_alive(pid):
        _remove_web_state(paths)
        return 0, "Web dashboard is not running"

    # Attempt graceful HTTP shutdown first.
    if token and port > 0:
        req = urllib.request.Request(
            f"http://{host}:{port}/api/action/shutdown",
            data=b"{}",
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Sethop-Token": token,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=2.0):
                pass
        except (urllib.error.URLError, TimeoutError, OSError):
            pass

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _is_pid_alive(pid):
        time.sleep(0.1)

    if _is_pid_alive(pid):
        if os.name == "nt":
            run_cmd(["taskkill", "/PID", str(pid), "/F"], timeout=10.0)
        else:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        deadline2 = time.monotonic() + 2.0
        while time.monotonic() < deadline2 and _is_pid_alive(pid):
            time.sleep(0.1)

    _remove_web_state(paths)
    return 0, f"Stopped web dashboard (PID {pid})"


def serve_web(
    collector: Collector,
    bind: Optional[str] = None,
    refresh_interval: Optional[float] = None,
    open_browser: bool = False,
    on_started: Optional[Callable[[str], None]] = None,
) -> int:
    """Run the local web dashboard until SIGINT/SIGTERM or /api/action/shutdown."""
    host, port = parse_bind_address(bind or f"{DEFAULT_WEB_HOST}:{DEFAULT_WEB_PORT}")
    state = WebDashboardState(collector, refresh_interval=refresh_interval)
    server = WebDashboardServer(state, host=host, port=port)

    def _handle_sig(signum: int, frame: object) -> None:
        threading.Thread(target=server.stop, daemon=True).start()

    prev_int = signal.getsignal(signal.SIGINT)
    prev_term = signal.getsignal(signal.SIGTERM) if hasattr(signal, "SIGTERM") else None
    try:
        signal.signal(signal.SIGINT, _handle_sig)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_sig)
    except ValueError:
        pass

    my_pid = os.getpid()
    try:
        server.start(background=True)
        bound_host, bound_port = server.bound_address
        url = server.launch_url
        _write_web_state(
            collector.paths,
            {
                "pid": my_pid,
                "host": bound_host,
                "port": bound_port,
                "token": state.token,
                "url": url,
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "log_file": str(collector.paths.web_log_file),
            },
        )
        if on_started is not None:
            on_started(url)
        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        while not server._stop_event.wait(0.25):
            pass
    finally:
        server.stop()
        state.close()
        _remove_web_state(collector.paths, expected_pid=my_pid)
        try:
            signal.signal(signal.SIGINT, prev_int)
            if prev_term is not None and hasattr(signal, "SIGTERM"):
                signal.signal(signal.SIGTERM, prev_term)
        except ValueError:
            pass
    return 0


__all__ = [
    "DEFAULT_WEB_HOST",
    "DEFAULT_WEB_PORT",
    "WEB_DIR",
    "WebDashboardServer",
    "WebDashboardState",
    "serve_web",
    "start_web_daemon",
    "stop_web_daemon",
    "web_daemon_status",
]
