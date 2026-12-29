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
import urllib.parse
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from . import __version__
from .collector import Collector, Snapshot
from .config import ConfigResult, load_config
from .core import launchd_load, launchd_unload
from .diagnostics import run_diagnostics
from .heal import HealConfig, HealEngine, HealPolicy, run_verified_hop
from .history import compute_stats
from .metrics import parse_bind_address
from .notify import Notifier, NotifyConfig
from .paths import Paths
from .probes import check_proxy_port, warp_cmd
from .report import build_report
from .util import (
    is_sudo_incorrect_password,
    is_sudo_password_required,
    run_cmd,
    run_cmd_stdin,
)

DEFAULT_WEB_HOST = "127.0.0.1"
DEFAULT_WEB_PORT = 9190
WEB_DIR = Path(__file__).resolve().parent / "web"

_STATIC_TYPES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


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
        self.token: str = token or secrets.token_urlsafe(24)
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

    def snapshot_payload(self) -> Dict[str, Any]:
        snap: Optional[Snapshot] = self.collector.last_snapshot
        snap_dict = snap.to_dict() if snap is not None else None
        with self.lock:
            return {
                "sethop_version": __version__,
                "seq": self._version_seq,
                "snapshot": snap_dict,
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
        hop_bin = resolved.hop_bin
        if not hop_bin or not hop_bin.exists():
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

            res = run_verified_hop(
                platform=self.platform,
                hop_bin=hop_bin,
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
            self.collector.invalidate_settings_cache()
            lines = [
                f"ok: {res.ok}",
                f"attempts: {res.attempts}",
                f"duration: {res.duration_s:.1f}s",
                f"pre_ip: {res.pre_ip or '—'}",
                f"post_ip: {res.post_ip or '—'}",
            ]
            if res.error:
                lines.append(f"error: {res.error}")
            self._record_command("Hop (verified IP rotation)", str(hop_bin), 0 if res.ok else 1, "\n".join(lines), res.duration_s)
            if res.ok:
                if not verified_recorded:
                    self.collector.record_hop(ok=True, duration_s=res.duration_s, attempts=res.attempts, pre_ip=res.pre_ip, post_ip=res.post_ip, verified=True)
                self.add_activity("ok", f"Hop verified ({res.post_ip}) in {res.duration_s:.1f}s")
                self.set_status(f"Hop verified: {res.post_ip}", "ok")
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
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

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
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)

                # Initial token exchange sets HttpOnly SameSite=Strict cookie and redirects cleanly.
                if path == "/" and "token" in query:
                    supplied = query["token"][0]
                    if hmac.compare_digest(supplied, state.token):
                        self.send_response(302)
                        self.send_header("Set-Cookie", f"sethop_token={state.token}; HttpOnly; SameSite=Strict; Path=/")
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

                if not self._authorized(query):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return

                if path == "/api/snapshot":
                    self._send_json(200, state.snapshot_payload())
                elif path == "/api/stats":
                    self._send_json(200, state.stats_data())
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
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)
                if not self._same_origin_ok():
                    self._send_json(403, {"ok": False, "error": "cross-origin request blocked"})
                    return
                if not self._authorized(query):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return

                length = min(65536, int(self.headers.get("Content-Length", "0") or 0))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8")) if raw else {}
                    if not isinstance(data, dict):
                        data = {}
                except (ValueError, UnicodeDecodeError):
                    self._send_json(400, {"ok": False, "error": "invalid json"})
                    return

                if path == "/api/action/sudo_auth":
                    pw = str(data.get("password", ""))
                    res = state.submit_sudo(pw)
                    pw = ""
                    self._send_json(200 if res.get("ok") else 400, res)
                    return
                if path == "/api/action/sudo_cancel":
                    self._send_json(200, state.cancel_sudo())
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
        self._server = http.server.ThreadingHTTPServer((self.host, self.port), self._make_handler())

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


def serve_web(
    collector: Collector,
    bind: Optional[str] = None,
    refresh_interval: Optional[float] = None,
    open_browser: bool = False,
    on_started: Optional[Callable[[str], None]] = None,
) -> int:
    """Run the local web dashboard until SIGINT/SIGTERM."""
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

    try:
        server.start(background=True)
        url = server.launch_url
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
]
