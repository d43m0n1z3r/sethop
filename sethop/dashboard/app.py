"""Interactive dashboard application controller and CLI entry point."""

from __future__ import annotations

import argparse
import collections
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

from ..collector import Collector, Snapshot
from ..config import ConfigResult, load_config
from ..core import launchd_load, launchd_unload
from ..diagnostics import run_diagnostics
from ..heal import HealConfig, HealEngine, HealPolicy, run_verified_hop
from ..history import compute_stats
from ..notify import Notifier, NotifyConfig
from ..paths import Paths
from ..probes import ServiceInfo, check_proxy_port, warp_cmd
from ..report import build_report
from ..router import run_native_hop
from ..usage import UsageTracker
from ..util import (
    is_sudo_incorrect_password,
    is_sudo_password_required,
    run_cmd,
    run_cmd_stdin,
)
from . import theme
from .agent import AgentClient, run_agent
from .input import build_keymap, copy_to_clipboard, parse_sgr_mouse, reverse_keymap
from .render import render_frame, render_once
from .views import (
    ActivityEntry,
    CommandOutput,
    PANEL_ORDER,
    PasswordPromptState,
    QuickAction,
    RenderState,
    filter_log_lines,
)
from .widgets import MouseEvent

# Lazy-loaded only for interactive TUI mode so headless flags never import blessed.
_BLESSED_TERM: Any = None


def _load_blessed_terminal():
    global _BLESSED_TERM
    if _BLESSED_TERM is None:
        try:
            from blessed import Terminal as _Terminal  # type: ignore

            _BLESSED_TERM = _Terminal
        except ImportError:
            _BLESSED_TERM = False
    return _BLESSED_TERM if _BLESSED_TERM is not False else None


def _default_quick_actions(keymap: Dict[str, str]) -> List[QuickAction]:
    return [
        QuickAction(keymap.get("hop", "h"), "Hop", "action_hop"),
        QuickAction(keymap.get("doctor", "d"), "Doctor", "action_doctor"),
        QuickAction(keymap.get("diagnostics", "D"), "Diag", "action_open_diagnostics"),
        QuickAction(keymap.get("report", "E"), "Report", "action_export_report"),
        QuickAction(keymap.get("toggle", "t"), "Toggle", "action_toggle"),
        QuickAction(keymap.get("connect", "c"), "Connect", "action_connect"),
        QuickAction(keymap.get("disconnect", "s"), "Disconnect", "action_disconnect"),
        QuickAction(keymap.get("fix_proxy", "f"), "Fix proxy", "action_fix_proxy"),
        QuickAction(keymap.get("start_services", "1"), "Start svc", "action_start_services"),
        QuickAction(keymap.get("stop_services", "0"), "Stop svc", "action_stop_services"),
        QuickAction(keymap.get("refresh", "r"), "Refresh", "action_refresh"),
        QuickAction(keymap.get("logs", "l"), "Logs", "action_open_logs"),
        QuickAction(keymap.get("analytics", "a"), "Stats", "action_open_analytics"),
        QuickAction(keymap.get("help", "?"), "Help", "action_open_help"),
    ]


class Dashboard:
    def __init__(
        self,
        refresh_interval: Optional[float] = None,
        config_path: Optional[Path] = None,
        profile: Optional[str] = None,
        collector: Optional[Collector] = None,
        attach: bool = False,
        script_dir: Optional[Path] = None,
    ) -> None:
        self.term: Any = None
        self.script_dir = Path(script_dir) if script_dir is not None else Path(__file__).resolve().parent
        self.paths = collector.paths if collector is not None else Paths.resolve(config_path=config_path)
        self.platform = self.paths.platform
        cli_overrides = (
            {"collector": {"refresh_interval": float(refresh_interval)}}
            if refresh_interval is not None
            else None
        )
        self.config: ConfigResult = load_config(
            paths=self.paths,
            config_path=config_path,
            profile=profile,
            cli_overrides=cli_overrides,
        )

        # Apply theme & color settings (respecting NO_COLOR).
        theme.set_theme(str(self.config.get("ui", "theme", "dark")))
        cfg_color = bool(self.config.get("ui", "color", True))
        theme.set_color_enabled(cfg_color and theme.supports_color())

        # Configurable keymap with collision validation.
        self.keymap, km_warnings = build_keymap(self.config.data.get("keys"))
        self._key_dispatch = reverse_keymap(self.keymap)
        self.quick_actions = _default_quick_actions(self.keymap)

        self.lock = threading.RLock()
        self.running = True
        self.paused = False
        cfg_refresh = float(self.config.get("collector", "refresh_interval", 2.0))
        self.refresh_interval = max(1.0, min(30.0, cfg_refresh))
        self.last_refresh_at = 0.0
        self.last_refresh_duration_ms = 0
        self.refreshing = False
        self.spin_idx = 0

        self.proxy_host = str(self.config.get("collector", "proxy_host", "127.0.0.1"))
        self.proxy_port = int(self.config.get("collector", "proxy_port", 40000))

        self.activity: Deque[ActivityEntry] = collections.deque(maxlen=200)
        self.last_command: Optional[CommandOutput] = None
        self.busy_action: Optional[str] = None
        self.status_message = ""
        self.status_level = "info"
        self.status_until = 0.0

        # Optional attach mode (falls back gracefully to embedded collector if agent absent).
        self.agent_client: Optional[AgentClient] = AgentClient(self.paths) if attach else None
        self.attached = False

        self.collector = collector or Collector(
            paths=self.paths,
            config=self.config,
            script_dir=self.script_dir,
            acquire_lock=True,
            on_event=self._on_collector_event,
        )
        self._owns_collector = collector is None

        # Opt-in self-healing and notifications (both OFF by default).
        self._action_lock = threading.Lock()
        self.notifier = Notifier(
            NotifyConfig.from_mapping(self.config.data.get("notifications")),
            platform=self.platform,
            audit_fn=lambda e, c, d: self.collector.history.append("notification", {"event": e, "channel": c, "detail": d}),
        )
        self.heal_policy = HealPolicy(HealConfig.from_mapping(self.config.data.get("heal")))
        self.heal_engine = HealEngine(
            self.heal_policy,
            platform=self.platform,
            warp_cli=self.collector.resolved_paths().warp_cli,
            openhop_exe=self.collector.resolved_paths().openhop_exe,
            launchd_plist=self.paths.launchd_plist,
            proxy_port=self.proxy_port,
            audit_fn=self.collector.record_heal_action,
            notify_fn=lambda ev, title, msg: self.notifier.enqueue(ev, title, msg),
            action_lock=self._action_lock,
        )

        # Mirror fields for convenient access & backwards compatibility.
        self.mode = "unknown"
        self.mode_detail = ""
        self.warp_status = "unknown"
        self.warp_detail = ""
        self.warp_mode = ""
        self.warp_protocol = ""
        self.backend = "warp"
        self.rootless = False
        self.pool_healthy = 0
        self.pool_total = 0
        self.desktop_installed = False
        self.desktop_wrapped = False
        self.desktop_commands = False
        self.desktop_detail = ""
        self.egress_ip = ""
        self.egress_meta = ""
        self.egress_latency_ms: Optional[int] = None
        self.connected_since: Optional[float] = None
        self.proxy_open: Optional[bool] = None
        self.services: List[ServiceInfo] = []
        self.rotation_count = self.collector.rotation_count
        self.guard_hops: Optional[int] = self.collector.guard_hops
        self.guard_burnt_count = self.collector.guard_burnt_count
        self.last_hop_ts: Optional[str] = self.collector.last_hop_ts
        self.quota_hit_count = self.collector.quota_hit_count
        self.last_quota_hit: Optional[str] = self.collector.last_quota_hit
        self.last_quota_ts: Optional[str] = self.collector.last_quota_ts
        self.opencode_log_file: Optional[Path] = self.collector.opencode_log_file
        self.log_tail_lines: List[str] = []
        self.stats: Dict[str, Any] = {}
        self.usage: Dict[str, Any] = {}
        self.usage_tracker = UsageTracker(
            self.paths,
            history_store=self.collector.history,
            config=self.config,
            ttl_seconds=10.0,
        )
        self.diagnostics_data: Optional[Dict[str, Any]] = None

        # Paths
        self.warp_cli: Optional[Path] = None
        self.hop_bin: Optional[Path] = None
        self.doctor_bin: Optional[Path] = None
        self.toggle_script: Optional[Path] = None
        self.openhop_shim: Optional[Path] = None
        self.openhop_exe: Optional[Path] = None
        self.launchd_plist = self.paths.launchd_plist
        self.state_file = self.paths.collector_state_file

        # UI navigation state
        self.view = "main"
        self.selected_action = 0
        focus_init = str(self.config.get("ui", "panel_focus", "warp"))
        self.focused_panel = focus_init if focus_init in PANEL_ORDER else "warp"
        self.scroll_offset = 0
        self.activity_scroll = 0
        self.logs_tab = "activity"
        self.follow_tail = True
        self.search_query = ""
        self.search_active = False
        self.search_match_index = 0
        self.search_match_count = 0
        self.pending_confirm: Optional[Tuple[str, Callable[[], None]]] = None
        # Masked password modal state (plaintext kept strictly in private _password_buf)
        self._password_prompt: Optional[PasswordPromptState] = None
        self._password_buf: str = ""
        self._password_on_submit: Optional[Callable[[str], None]] = None
        self._password_on_cancel: Optional[Callable[[], None]] = None
        self._stdin_runner = run_cmd_stdin
        self.hit_boxes: List[Any] = []
        self._snapshot_mode = False
        self._last_size: Tuple[int, int] = (0, 0)
        self._last_view = ""
        self._needs_full_clear = True

        self.resolve_paths()
        for err_msg in self.config.errors:
            self.add_activity("error", f"Config error: {err_msg}")
        for warn_msg in list(self.config.warnings) + km_warnings:
            self.add_activity("warn", f"Config warning: {warn_msg}")
        if self.collector.read_only:
            self.add_activity("warn", f"Collector {self.collector.writer_status}")
            self.set_status("Read-only mode: another instance holds history lock", "warn", 8.0)
        self.add_activity("info", f"Dashboard ready ({self.platform})")

    def _on_collector_event(self, event_type: str, data: Dict[str, Any]) -> None:
        if event_type == "warp_transition":
            new_st = str(data.get("to", "unknown"))
            prev_st = str(data.get("from", "unknown"))
            level = "ok" if new_st == "connected" else ("warn" if new_st in ("connecting", "disconnected", "tos_required") else "error")
            self.add_activity(level, f"WARP state: {prev_st} -> {new_st}")
        elif event_type == "service_transition":
            svc = str(data.get("service", "svc"))
            prev_s = str(data.get("from", "unknown"))
            new_s = str(data.get("to", "unknown"))
            level = "ok" if new_s == "active" else ("error" if new_s == "failed" else "warn")
            self.add_activity(level, f"Service {svc}: {prev_s} -> {new_s}")
            if new_s in ("failed", "inactive"):
                self.notifier.enqueue("service_down", f"sethop: {svc} {new_s}", f"{svc} changed from {prev_s} to {new_s}")
        elif event_type == "quota_hit":
            summary = str(data.get("summary", ""))
            self.add_activity("warn", f"Quota hit detected: {summary[:60]}")
            self.notifier.enqueue("quota_hit", "sethop: quota hit", summary[:200])

    def resolve_paths(self) -> None:
        resolved = self.collector.resolved_paths()
        self.warp_cli = resolved.warp_cli
        self.hop_bin = resolved.hop_bin
        self.doctor_bin = resolved.doctor_bin
        self.toggle_script = resolved.toggle_script
        self.openhop_shim = resolved.openhop_shim
        self.openhop_exe = resolved.openhop_exe
        self.launchd_plist = resolved.launchd_plist or self.paths.launchd_plist
        self.heal_engine.warp_cli = resolved.warp_cli
        self.heal_engine.openhop_exe = resolved.openhop_exe
        self.heal_engine.launchd_plist = self.launchd_plist

    def add_activity(self, level: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.activity.append(ActivityEntry(ts, level, message))

    def set_status(self, message: str, level: str = "info", duration: float = 5.0) -> None:
        with self.lock:
            self.status_message = message
            self.status_level = level
            self.status_until = time.monotonic() + duration

    def _sync_from_snapshot(self, snap: Snapshot) -> None:
        with self.lock:
            self.mode = snap.mode
            self.mode_detail = snap.mode_detail
            self.proxy_open = snap.proxy_open
            self.warp_status = snap.warp_status
            self.warp_detail = snap.warp_detail
            self.warp_mode = snap.warp_mode
            self.warp_protocol = snap.warp_protocol
            self.backend = getattr(snap, "backend", "warp")
            self.rootless = bool(getattr(snap, "rootless", False))
            self.pool_healthy = int(getattr(snap, "pool_healthy", 0) or 0)
            self.pool_total = int(getattr(snap, "pool_total", 0) or 0)
            self.desktop_installed = bool(getattr(snap, "desktop_installed", False))
            self.desktop_wrapped = bool(getattr(snap, "desktop_wrapped", False))
            self.desktop_commands = bool(getattr(snap, "desktop_commands", False))
            self.desktop_detail = str(getattr(snap, "desktop_detail", "") or "")
            self.egress_ip = snap.egress_ip
            self.egress_meta = snap.egress_meta
            self.egress_latency_ms = snap.egress_latency_ms
            self.connected_since = self.collector.connected_since
            self.services = list(snap.services)
            self.rotation_count = snap.rotation_count
            self.guard_hops = snap.guard_hops
            self.guard_burnt_count = snap.guard_burnt_count
            self.last_hop_ts = snap.last_hop_ts
            self.quota_hit_count = snap.quota_hit_count
            self.last_quota_hit = snap.last_quota_hit
            self.last_quota_ts = snap.last_quota_ts
            self.opencode_log_file = Path(snap.opencode_log_file) if snap.opencode_log_file else None
            self.log_tail_lines = list(self.collector.log_tail_lines)
            self.last_refresh_at = self.collector.last_refresh_at
            self.last_refresh_duration_ms = snap.refresh_duration_ms

    def _sync_from_dict(self, data: Dict[str, Any]) -> None:
        proxy = data.get("proxy") or {}
        warp = data.get("warp") or {}
        tel = data.get("telemetry") or {}
        col = data.get("collector") or {}
        with self.lock:
            self.mode = str(data.get("mode", "unknown"))
            self.mode_detail = str(data.get("mode_detail", ""))
            self.proxy_open = proxy.get("open")
            self.warp_status = str(warp.get("status", "unknown"))
            self.warp_detail = str(warp.get("detail", ""))
            self.warp_mode = str(warp.get("mode", ""))
            self.warp_protocol = str(warp.get("protocol", ""))
            be = data.get("backend") if isinstance(data.get("backend"), dict) else {}
            self.backend = str(be.get("name", "warp"))
            self.rootless = bool(be.get("rootless", False))
            self.pool_healthy = int(be.get("pool_healthy", 0) or 0)
            self.pool_total = int(be.get("pool_total", 0) or 0)
            dk = data.get("desktop") if isinstance(data.get("desktop"), dict) else {}
            self.desktop_installed = bool(dk.get("installed", False))
            self.desktop_wrapped = bool(dk.get("wrapped", False))
            self.desktop_commands = bool(dk.get("commands_installed", False))
            self.desktop_detail = str(dk.get("detail", "") or "")
            self.egress_ip = str(warp.get("egress_ip", ""))
            self.egress_meta = str(warp.get("egress_meta", ""))
            self.egress_latency_ms = warp.get("egress_latency_ms")
            self.services = [
                ServiceInfo(s.get("key", ""), s.get("label", ""), s.get("state", "unknown"), s.get("note", ""))
                for s in (data.get("services") or [])
                if isinstance(s, dict)
            ]
            self.rotation_count = int(tel.get("rotation_count", 0) or 0)
            self.guard_hops = tel.get("guard_hops")
            self.guard_burnt_count = int(tel.get("guard_burnt_count", 0) or 0)
            self.last_hop_ts = tel.get("last_hop_ts")
            self.quota_hit_count = int(tel.get("quota_hit_count", 0) or 0)
            self.last_quota_hit = tel.get("last_quota_hit")
            self.last_quota_ts = tel.get("last_quota_ts")
            self.last_refresh_duration_ms = int(col.get("refresh_duration_ms", 0) or 0)
            self.last_refresh_at = time.monotonic()

    def _refresh_stats(self) -> None:
        events = self.collector.history.read_events()
        reset_utc = str(self.config.get("quota", "reset_time_utc", "01:05"))
        usage_data = self.usage_tracker.get(days=7)
        with self.lock:
            self.stats = compute_stats(events, reset_time_utc=reset_utc)
            self.usage = usage_data

    def refresh(self, force_egress: bool = False) -> None:
        with self.lock:
            if self.refreshing:
                return
            self.refreshing = True
        try:
            if self.agent_client is not None:
                ok, payload, err = self.agent_client.fetch_snapshot()
                if ok and payload is not None:
                    self.attached = True
                    self._sync_from_dict(payload)
                    return
                if self.attached:
                    self.add_activity("warn", f"Agent disconnected ({err}); falling back to embedded collector")
                self.attached = False
            self.resolve_paths()
            snap = self.collector.refresh(force_egress=force_egress)
            self._sync_from_snapshot(snap)
            if self.view == "analytics":
                self._refresh_stats()
            if not self.collector.read_only and self.heal_policy.config.enabled:
                decisions = self.heal_policy.evaluate(
                    snap,
                    paused=self.paused,
                    manual_busy=bool(self.busy_action),
                )
                for dec in decisions:
                    if not dec.suppressed:
                        threading.Thread(target=self.heal_engine.execute_decision, args=(dec,), daemon=True).start()
        finally:
            with self.lock:
                self.refreshing = False

    def start_background_refresh(self, force_egress: bool = False) -> None:
        with self.lock:
            if self.refreshing:
                return
        threading.Thread(target=self.refresh, args=(force_egress,), daemon=True).start()

    def _render_state(self) -> RenderState:
        return RenderState(
            platform=self.platform,
            mode=self.mode,
            mode_detail=self.mode_detail,
            proxy_port=self.proxy_port,
            proxy_open=self.proxy_open,
            warp_status=self.warp_status,
            warp_detail=self.warp_detail,
            warp_mode=self.warp_mode,
            warp_protocol=self.warp_protocol,
            backend=self.backend,
            rootless=self.rootless,
            pool_healthy=self.pool_healthy,
            pool_total=self.pool_total,
            desktop_installed=self.desktop_installed,
            desktop_wrapped=self.desktop_wrapped,
            desktop_commands=self.desktop_commands,
            desktop_detail=self.desktop_detail,
            egress_ip=self.egress_ip,
            egress_meta=self.egress_meta,
            egress_latency_ms=self.egress_latency_ms,
            connected_since=self.connected_since,
            services=list(self.services),
            rotation_count=self.rotation_count,
            guard_hops=self.guard_hops,
            guard_burnt_count=self.guard_burnt_count,
            last_hop_ts=self.last_hop_ts,
            quota_hit_count=self.quota_hit_count,
            last_quota_hit=self.last_quota_hit,
            last_quota_ts=self.last_quota_ts,
            opencode_log_file=self.opencode_log_file,
            log_tail_lines=list(self.log_tail_lines),
            activity=list(self.activity),
            last_command=self.last_command,
            quick_actions=list(self.quick_actions),
            selected_action=self.selected_action,
            focused_panel=self.focused_panel,
            view=self.view,
            logs_tab=self.logs_tab,
            follow_tail=self.follow_tail,
            search_query=self.search_query,
            search_active=self.search_active,
            search_match_index=self.search_match_index,
            search_match_count=self.search_match_count,
            scroll_offset=self.scroll_offset,
            activity_scroll=self.activity_scroll,
            paused=self.paused,
            refreshing=self.refreshing,
            refresh_interval=self.refresh_interval,
            last_refresh_at=self.last_refresh_at,
            last_refresh_duration_ms=self.last_refresh_duration_ms,
            spin_idx=self.spin_idx,
            busy_action=self.busy_action,
            status_message=self.status_message,
            status_level=self.status_level,
            status_until=self.status_until,
            pending_confirm_prompt=self.pending_confirm[0] if self.pending_confirm else None,
            password_prompt=(
                PasswordPromptState(
                    title=self._password_prompt.title,
                    reason=self._password_prompt.reason,
                    masked_len=len(self._password_buf),
                    error=self._password_prompt.error,
                    attempts_left=self._password_prompt.attempts_left,
                )
                if self._password_prompt is not None
                else None
            ),
            snapshot_mode=self._snapshot_mode,
            read_only=self.collector.read_only,
            stats=dict(self.stats),
            usage=dict(self.usage),
            diagnostics_data=self.diagnostics_data,
            paths_summary=[
                ("warp-cli", self.warp_cli),
                ("hop", self.hop_bin),
                ("doctor", self.doctor_bin),
                ("toggle", self.toggle_script),
                ("shim", self.openhop_shim if self.platform != "windows" else self.openhop_exe),
                ("opencode log", self.opencode_log_file),
                ("state file", self.state_file if self.state_file.exists() else None),
            ],
            keymap=dict(self.keymap),
        )

    def render_frame(self, width: int, height: int) -> List[str]:
        with self.lock:
            rs = self._render_state()
            lines = render_frame(rs, width, height)
            self.hit_boxes = rs.hit_boxes
            self.scroll_offset = rs.scroll_offset
            self.activity_scroll = rs.activity_scroll
            self.search_match_count = rs.search_match_count
            return lines

    def render_once(self) -> str:
        self._snapshot_mode = True
        self.refresh(force_egress=True)
        try:
            term_w = shutil.get_terminal_size((96, 28)).columns
        except OSError:
            term_w = 96
        return render_once(self._render_state(), width=term_w)

    # ------------------------------------------------------------------ actions
    # ------------------------------------------------- reusable password popup
    def request_password(
        self,
        title: str,
        reason: str,
        on_submit: Callable[[str], None],
        on_cancel: Optional[Callable[[], None]] = None,
        error: str = "",
        attempts_left: int = 3,
    ) -> None:
        """Open the centered masked password popup (never logs or stores plaintext)."""
        with self.lock:
            self._password_buf = ""
            self._password_prompt = PasswordPromptState(
                title=title,
                reason=reason,
                masked_len=0,
                error=error,
                attempts_left=max(1, attempts_left),
            )
            self._password_on_submit = on_submit
            self._password_on_cancel = on_cancel

    def _clear_password_prompt(self) -> None:
        with self.lock:
            self._password_buf = ""
            self._password_prompt = None
            self._password_on_submit = None
            self._password_on_cancel = None

    def _prompt_sudo_retry(
        self,
        reason: str,
        retry_fn: Callable[[], None],
        *,
        title: str = "Sudo password required",
        error: str = "",
        attempts_left: int = 3,
    ) -> None:
        """Prompt for sudo password, validate via `sudo -S -p "" -v`, then invoke retry_fn."""

        def _submit(password: str) -> None:
            def _worker() -> None:
                pw_local = password
                retry_callback: Optional[Callable[[], None]] = None
                try:
                    rc, out, err, run_err = self._stdin_runner(
                        ["sudo", "-S", "-p", "", "-v"],
                        pw_local + "\n",
                        timeout=15.0,
                    )
                finally:
                    pw_local = ""  # drop reference immediately
                if rc == 0 and not run_err:
                    self.add_activity("ok", "Administrator authentication succeeded")
                    retry_callback = retry_fn
                elif is_sudo_incorrect_password(rc, out, err) and attempts_left > 1:
                    self._prompt_sudo_retry(
                        reason,
                        retry_fn,
                        title=title,
                        error="Incorrect password — try again",
                        attempts_left=attempts_left - 1,
                    )
                else:
                    detail = run_err or (err.strip() or out.strip() or f"exit {rc}").splitlines()[0]
                    self.add_activity("error", f"Sudo authentication failed ({detail})")
                    self.set_status(f"Sudo failed: {detail[:60]}", "error", 6.0)
                return retry_callback

            self._run_action_async("Authenticating with sudo", _worker, on_after=True)

        def _cancel() -> None:
            self.set_status("Password prompt cancelled", "info", 2.5)

        self.request_password(
            title=title,
            reason=reason,
            on_submit=_submit,
            on_cancel=_cancel,
            error=error,
            attempts_left=attempts_left,
        )

    def _run_sudo_cmd_with_popup(
        self,
        priv_argv: Sequence[str],
        label: str,
        on_done: Callable[[Optional[int], str, str, Optional[str]], None],
        *,
        timeout: float = 15.0,
        allow_popup: bool = True,
        attempts_left: int = 3,
        error: str = "",
        password: Optional[str] = None,
    ) -> None:
        """Run `sudo -n <priv_argv>`, opening the masked popup only if a password is required."""
        if password is not None:
            pw_local = password
            try:
                rc, out, err, run_err = self._stdin_runner(
                    ["sudo", "-S", "-p", "", *priv_argv],
                    pw_local + "\n",
                    timeout=timeout,
                )
            finally:
                pw_local = ""
        else:
            rc, out, err, run_err = self.collector.runner(["sudo", "-n", *priv_argv], timeout=timeout)

        if password is None and allow_popup and is_sudo_password_required(rc, out, err, run_err):
            reason = "sudo " + " ".join(priv_argv)

            def _submit(pw: str) -> None:
                def _retry_task() -> None:
                    self._run_sudo_cmd_with_popup(
                        priv_argv,
                        label,
                        on_done,
                        timeout=timeout,
                        allow_popup=True,
                        attempts_left=attempts_left,
                        password=pw,
                    )

                self._run_action_async(label, _retry_task)

            self.request_password(
                title="Sudo password required",
                reason=reason,
                on_submit=_submit,
                on_cancel=lambda: self.set_status("Cancelled", "info", 2.0),
                error=error,
                attempts_left=attempts_left,
            )
            return

        if is_sudo_incorrect_password(rc, out, err) and attempts_left > 1:
            reason = "sudo " + " ".join(priv_argv)

            def _submit_again(pw: str) -> None:
                def _retry_task() -> None:
                    self._run_sudo_cmd_with_popup(
                        priv_argv,
                        label,
                        on_done,
                        timeout=timeout,
                        allow_popup=True,
                        attempts_left=attempts_left - 1,
                        password=pw,
                    )

                self._run_action_async(label, _retry_task)

            self.request_password(
                title="Sudo password required",
                reason=reason,
                on_submit=_submit_again,
                on_cancel=lambda: self.set_status("Cancelled", "info", 2.0),
                error="Incorrect password — try again",
                attempts_left=attempts_left - 1,
            )
            return

        on_done(rc, out, err, run_err)

    def _run_action_async(self, label: str, fn: Callable[[], Any], on_after: bool = False) -> None:
        with self.lock:
            if self.busy_action:
                self.set_status(f"Busy: {self.busy_action} is still running", "warn", 3.0)
                return
            self.busy_action = label
        self.set_status(f"{label}…", "info", 120.0)

        def worker() -> None:
            acquired = self._action_lock.acquire(blocking=True, timeout=5.0)
            after_cb: Optional[Callable[[], None]] = None
            try:
                res = fn()
                if on_after and callable(res):
                    after_cb = res
            except Exception as exc:
                self.add_activity("error", f"{label} error: {exc}")
                self.set_status(f"{label} failed: {exc}", "error", 6.0)
            finally:
                if acquired:
                    self._action_lock.release()
                with self.lock:
                    self.busy_action = None
            if after_cb is not None:
                after_cb()

        threading.Thread(target=worker, daemon=True).start()

    def _record_command(self, title: str, cmd_display: str, rc: Optional[int], out: str, err: str, run_err: Optional[str], duration: float) -> CommandOutput:
        parts = [p for p in (out.rstrip(), err.rstrip(), f"Error: {run_err}" if run_err else "") if p]
        body = "\n".join(parts) if parts else "(no output)"
        res = CommandOutput(
            title=title,
            command=cmd_display,
            returncode=rc,
            output=body,
            duration_s=duration,
            timestamp=datetime.now().strftime("%H:%M:%S"),
        )
        with self.lock:
            self.last_command = res
        return res

    def action_hop(self) -> None:
        use_native = bool(self.config.get("router", "native_hop", True)) and (
            self.warp_cli is not None and self.warp_cli.exists() and self.platform != "windows"
        )
        if not use_native and (not self.hop_bin or not self.hop_bin.exists()):
            msg = "opencode-unlimited-hop not found — run installer first" if self.platform != "windows" else "openhop.exe not found"
            self.add_activity("error", msg)
            self.set_status(msg, "error", 6.0)
            return

        hop_bin = self.hop_bin
        warp_cli = self.warp_cli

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
                    burnt=False,
                )

            if use_native:
                res = run_native_hop(
                    paths=self.paths,
                    warp_cli=warp_cli,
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
            summary_lines = [
                f"ok: {res.ok}",
                f"attempts: {res.attempts}",
                f"duration: {res.duration_s:.1f}s",
                f"pre_ip: {res.pre_ip or '—'}",
                f"post_ip: {res.post_ip or '—'}",
            ]
            if res.colo:
                summary_lines.append(f"colo: {res.colo}")
            if res.opencode_ok:
                summary_lines.append("opencode.ai: reachable")
            if res.resumed_sessions:
                summary_lines.append(f"resumed_sessions: {res.resumed_sessions}")
            if res.recycled_burnt:
                summary_lines.append("recycled_burnt: true")
            if res.burnt:
                summary_lines.append("burnt: true")
            if res.error:
                summary_lines.append(f"error: {res.error}")
            self._record_command(
                "Hop (verified IP rotation)",
                cmd_label,
                0 if res.ok else 1,
                "\n".join(summary_lines),
                "",
                None,
                res.duration_s,
            )
            if res.ok:
                if not verified_recorded:
                    self.collector.record_hop(
                        ok=True,
                        duration_s=res.duration_s,
                        attempts=res.attempts,
                        pre_ip=res.pre_ip,
                        post_ip=res.post_ip,
                        verified=True,
                    )
                extra = f" · {res.colo}" if res.colo else ""
                if res.resumed_sessions:
                    extra += f" · resumed {res.resumed_sessions}"
                self.add_activity("ok", f"Hop verified ({res.post_ip}{extra}) in {res.duration_s:.1f}s ({res.attempts} tries)")
                self.set_status(f"Hop verified: {res.post_ip}{extra} ({res.duration_s:.1f}s)", "ok", 5.0)
            else:
                self.collector.record_hop(
                    ok=False,
                    duration_s=res.duration_s,
                    attempts=res.attempts,
                    pre_ip=res.pre_ip,
                    post_ip=res.post_ip,
                    verified=False,
                    burnt=res.burnt,
                    error=res.error,
                )
                self.notifier.enqueue("hop_failed", "sethop: hop failed", res.error or "verification failed")
                self.add_activity("error", f"Hop failed after {res.attempts} attempts ({res.error})")
                self.set_status(f"Hop failed ({res.error}) — press [o] for output", "error", 7.0)
                with self.lock:
                    self.view = "output"
                    self.scroll_offset = 0
                    self._needs_full_clear = True
            self.refresh(force_egress=True)

        self._run_action_async("Hopping to verified new IP", task)

    def action_doctor(self) -> None:
        if not self.doctor_bin or not self.doctor_bin.exists():
            msg = "opencode-unlimited-doctor not found — run installer first" if self.platform != "windows" else "openhop.exe not found"
            self.add_activity("error", msg)
            self.set_status(msg, "error", 6.0)
            return

        def task() -> None:
            argv = [str(self.doctor_bin), "--doctor"] if self.platform == "windows" else [str(self.doctor_bin)]
            t0 = time.monotonic()
            rc, out, err, run_err = run_cmd(argv, timeout=45.0)
            dur = time.monotonic() - t0
            self._record_command("Health check (doctor)", " ".join(argv), rc, out, err, run_err, dur)
            level = "ok" if rc == 0 else "error"
            summary = f"Doctor finished (exit {rc})" if rc is not None else f"Doctor error: {run_err}"
            self.add_activity(level, f"{summary} in {dur:.1f}s")
            self.set_status(summary, level, 5.0)
            with self.lock:
                self.view = "output"
                self.scroll_offset = 0
                self._needs_full_clear = True

        self._run_action_async("Running doctor", task)

    def action_toggle(self) -> None:
        target = "account" if self.mode == "unlimited" else "unlimited"
        if not self.toggle_script or not self.toggle_script.exists():
            msg = "toggle script not found" if self.platform != "windows" else "toggle.ps1 not found"
            self.add_activity("error", msg)
            self.set_status(msg, "error", 6.0)
            return
        self.pending_confirm = (f"Switch mode from {self.mode} to {target}?", lambda: self._execute_toggle(target))

    def _execute_toggle(self, target: str, allow_sudo_retry: bool = True) -> None:
        script = self.toggle_script
        if script is None:
            return

        def task() -> None:
            argv = ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script), target] if self.platform == "windows" else ["bash", str(script), target]
            t0 = time.monotonic()
            rc, out, err, run_err = run_cmd(argv, timeout=90.0)
            dur = time.monotonic() - t0
            self._record_command(f"Toggle mode → {target}", " ".join(argv), rc, out, err, run_err, dur)
            if rc == 0:
                self.add_activity("ok", f"Switched mode to {target} ({dur:.1f}s)")
                self.set_status(f"Mode switched to {target}", "ok", 5.0)
            else:
                reason = run_err or f"exit code {rc}"
                if self.platform != "windows" and allow_sudo_retry and is_sudo_password_required(rc, out, err, run_err):
                    self._prompt_sudo_retry(
                        f"Switch mode to {target} (toggle.sh)",
                        lambda: self._execute_toggle(target, allow_sudo_retry=False),
                    )
                    return
                self.add_activity("error", f"Mode toggle failed ({reason})")
                self.set_status(f"Toggle failed ({reason}) — press [o] for output", "error", 7.0)
                with self.lock:
                    self.view = "output"
                    self.scroll_offset = 0
                    self._needs_full_clear = True
            self.collector.invalidate_paths_cache()
            self.collector.invalidate_settings_cache()
            self.refresh(force_egress=True)

        self._run_action_async(f"Switching to {target} mode", task)

    def action_connect(self) -> None:
        if not self.warp_cli or not self.warp_cli.exists():
            self.add_activity("error", "warp-cli not installed")
            self.set_status("warp-cli not installed", "error", 5.0)
            return

        def task() -> None:
            t0 = time.monotonic()
            rc, out, err, run_err = warp_cmd(self.warp_cli, ("connect",), timeout=20.0)
            self._record_command("WARP connect", f"{self.warp_cli} --accept-tos connect", rc, out, err, run_err, time.monotonic() - t0)
            if rc == 0:
                self.add_activity("ok", "WARP connect requested")
                self.set_status("WARP connect requested", "ok", 4.0)
            else:
                msg = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                self.add_activity("error", f"WARP connect failed: {msg}")
                self.set_status(f"Connect failed: {msg[:60]}", "error", 6.0)
            self.collector.invalidate_settings_cache()
            self.refresh(force_egress=True)

        self._run_action_async("Connecting WARP", task)

    def action_disconnect(self) -> None:
        if not self.warp_cli or not self.warp_cli.exists():
            self.add_activity("error", "warp-cli not installed")
            self.set_status("warp-cli not installed", "error", 5.0)
            return

        def task() -> None:
            t0 = time.monotonic()
            rc, out, err, run_err = warp_cmd(self.warp_cli, ("disconnect",), timeout=20.0)
            self._record_command("WARP disconnect", f"{self.warp_cli} --accept-tos disconnect", rc, out, err, run_err, time.monotonic() - t0)
            if rc == 0:
                self.add_activity("ok", "WARP disconnected")
                self.set_status("WARP disconnected", "ok", 4.0)
            else:
                msg = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                self.add_activity("error", f"WARP disconnect failed: {msg}")
                self.set_status(f"Disconnect failed: {msg[:60]}", "error", 6.0)
            self.collector.invalidate_settings_cache()
            self.refresh(force_egress=False)

        self._run_action_async("Disconnecting WARP", task)

    def action_fix_proxy(self, allow_sudo_retry: bool = True) -> None:
        if not self.warp_cli or not self.warp_cli.exists():
            self.add_activity("error", "warp-cli not installed")
            self.set_status("warp-cli not installed", "error", 5.0)
            return

        def task() -> None:
            t0 = time.monotonic()
            logs: List[str] = []
            errors = 0
            needs_pw = False

            if self.platform == "linux":
                rc, out, err, run_err = self.collector.runner(
                    ["systemctl", "--user", "stop", "warp-taskbar.service"],
                    timeout=5.0,
                )
                if rc == 0:
                    logs.append("warp-taskbar.service: stopped")
                else:
                    detail = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                    logs.append(f"warp-taskbar.service: skipped ({detail})")

            for label, args, timeout in (
                ("protocol MASQUE", ("tunnel", "protocol", "set", "MASQUE"), 10.0),
                ("mode proxy", ("mode", "proxy"), 10.0),
                (f"proxy port {self.proxy_port}", ("proxy", "port", str(self.proxy_port)), 10.0),
                ("connect", ("connect",), 15.0),
            ):
                rc, out, err, run_err = warp_cmd(self.warp_cli, args, timeout=timeout, runner=self.collector.runner)
                if rc == 0 and not run_err:
                    logs.append(f"{label}: ok")
                elif self.platform != "windows" and allow_sudo_retry and is_sudo_password_required(rc, out, err, run_err):
                    needs_pw = True
                    break
                else:
                    errors += 1
                    detail = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                    logs.append(f"{label}: failed ({detail})")

            if needs_pw:
                self._prompt_sudo_retry(
                    f"Fix WARP proxy (:{self.proxy_port})",
                    lambda: self.action_fix_proxy(allow_sudo_retry=False),
                )
                return

            listening = False
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if check_proxy_port(self.proxy_host, self.proxy_port, timeout=0.35, connector=self.collector.connector):
                    listening = True
                    break
                time.sleep(0.5)

            if listening:
                logs.append(f"port {self.proxy_port}: listening")
            else:
                errors += 1
                logs.append(f"port {self.proxy_port}: not listening after 10s")

            self._record_command(
                "Fix WARP proxy",
                f"warp-cli MASQUE + proxy :{self.proxy_port}",
                0 if errors == 0 else 1,
                "\n".join(logs),
                "",
                None,
                time.monotonic() - t0,
            )
            self.collector.invalidate_settings_cache()
            if errors == 0:
                self.add_activity("ok", f"WARP proxy fixed (MASQUE, :{self.proxy_port} listening)")
                self.set_status(f"WARP proxy ready on :{self.proxy_port}", "ok", 5.0)
            else:
                self.add_activity("error", f"Fix proxy failed — {logs[-1]}")
                self.set_status("Fix proxy failed — press [o] for details", "error", 7.0)
                with self.lock:
                    self.view = "output"
                    self.scroll_offset = 0
                    self._needs_full_clear = True
            self.refresh(force_egress=True)

        self._run_action_async(f"Fixing WARP proxy (:{self.proxy_port})", task)

    def action_start_services(self, allow_sudo_retry: bool = True) -> None:
        def task() -> None:
            t0 = time.monotonic()
            logs: List[str] = []
            errors = 0
            needs_pw = False
            if self.platform == "linux":
                rc, out, err, run_err = self.collector.runner(
                    ["sudo", "-n", "systemctl", "start", "opencode-unlimited-keeper.service"],
                    timeout=15.0,
                )
                if rc == 0 and not run_err:
                    logs.append("keeper: started")
                elif allow_sudo_retry and is_sudo_password_required(rc, out, err, run_err):
                    needs_pw = True
                else:
                    errors += 1
                    detail = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                    logs.append(f"keeper: failed ({detail})")
                if not needs_pw:
                    rc_g, out_g, err_g, run_err_g = self.collector.runner(
                        ["systemctl", "--user", "start", "opencode-unlimited-guard.service"],
                        timeout=15.0,
                    )
                    if rc_g == 0 and not run_err_g:
                        logs.append("guard: started")
                    else:
                        errors += 1
                        detail_g = (err_g.strip() or out_g.strip() or run_err_g or f"exit {rc_g}").splitlines()[0]
                        logs.append(f"guard: failed ({detail_g})")
            elif self.platform == "macos":
                ok_ld, msg = launchd_load(self.paths, runner=self.collector.runner)
                if not ok_ld and allow_sudo_retry and is_sudo_password_required(1, "", msg, None):
                    needs_pw = True
                else:
                    logs.append(msg)
                    if not ok_ld:
                        errors += 1
            elif self.platform == "windows":
                if self.openhop_exe and self.openhop_exe.exists():
                    try:
                        subprocess.Popen([str(self.openhop_exe), "--tray"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        logs.append(f"Launched {self.openhop_exe} --tray")
                    except OSError as exc:
                        errors += 1
                        logs.append(str(exc))
                else:
                    errors += 1
                    logs.append("openhop.exe not found — run installers\\install.ps1 first")
            if needs_pw:
                reason = (
                    "sudo launchctl bootstrap opencode-unlimited.plist"
                    if self.platform == "macos"
                    else "sudo systemctl start opencode-unlimited-keeper.service"
                )
                self._prompt_sudo_retry(
                    reason,
                    lambda: self.action_start_services(allow_sudo_retry=False),
                )
                return
            self._record_command("Start services", "start openhop services", 0 if errors == 0 else 1, "\n".join(logs), "", None, time.monotonic() - t0)
            self.add_activity("ok" if errors == 0 else "error", logs[0] if logs else "Services started")
            self.set_status("Services started" if errors == 0 else "Service start failed — press [o] for details", "ok" if errors == 0 else "error", 5.0)
            self.refresh(force_egress=True)

        self._run_action_async("Starting services", task)

    def action_stop_services(self) -> None:
        self.pending_confirm = ("Stop openhop background services?", self._execute_stop_services)

    def _execute_stop_services(self, allow_sudo_retry: bool = True) -> None:
        def task() -> None:
            t0 = time.monotonic()
            logs: List[str] = []
            errors = 0
            needs_pw = False
            if self.platform == "linux":
                rc_g, out_g, err_g, run_err_g = self.collector.runner(
                    ["systemctl", "--user", "stop", "opencode-unlimited-guard.service"],
                    timeout=15.0,
                )
                if rc_g == 0 and not run_err_g:
                    logs.append("guard: stopped")
                else:
                    errors += 1
                    detail_g = (err_g.strip() or out_g.strip() or run_err_g or f"exit {rc_g}").splitlines()[0]
                    logs.append(f"guard: failed ({detail_g})")
                rc, out, err, run_err = self.collector.runner(
                    ["sudo", "-n", "systemctl", "stop", "opencode-unlimited-keeper.service"],
                    timeout=15.0,
                )
                if rc == 0 and not run_err:
                    logs.append("keeper: stopped")
                elif allow_sudo_retry and is_sudo_password_required(rc, out, err, run_err):
                    needs_pw = True
                else:
                    errors += 1
                    detail = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                    logs.append(f"keeper: failed ({detail})")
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
                        detail = f"{detail} (re-run sethop as Administrator to stop an elevated process)"
                    logs.append(detail)
                else:
                    logs.append("openhop.exe stopped")
            if needs_pw:
                reason = (
                    "sudo launchctl bootout opencode-unlimited.plist"
                    if self.platform == "macos"
                    else "sudo systemctl stop opencode-unlimited-keeper.service"
                )
                self._prompt_sudo_retry(
                    reason,
                    lambda: self._execute_stop_services(allow_sudo_retry=False),
                )
                return
            self._record_command("Stop services", "stop openhop services", 0 if errors == 0 else 1, "\n".join(logs), "", None, time.monotonic() - t0)
            self.add_activity("ok" if errors == 0 else "error", logs[0] if logs else "Services stopped")
            self.set_status("Services stopped" if errors == 0 else "Service stop failed — press [o] for details", "ok" if errors == 0 else "error", 5.0)
            self.refresh(force_egress=False)

        self._run_action_async("Stopping services", task)

    def action_refresh(self) -> None:
        self.set_status("Refreshing status…", "info", 2.0)
        self.start_background_refresh(force_egress=True)

    def action_open_logs(self) -> None:
        self.view = "logs"
        self.scroll_offset = 0
        self._needs_full_clear = True

    def action_open_analytics(self) -> None:
        self._refresh_stats()
        self.view = "analytics"
        self.scroll_offset = 0
        self._needs_full_clear = True

    def action_open_diagnostics(self) -> None:
        self.view = "diagnostics"
        self.scroll_offset = 0
        self._needs_full_clear = True
        self._run_diagnostics_async()

    def _run_diagnostics_async(self, allow_sudo_retry: bool = True) -> None:
        def task() -> None:
            data = run_diagnostics(
                self.paths,
                proxy_host=self.proxy_host,
                proxy_port=self.proxy_port,
                timeout=float(self.config.get("diagnostics", "timeout", 10.0)),
                endpoint_samples=int(self.config.get("diagnostics", "endpoint_samples", 3)),
                runner=self.collector.runner,
                fetcher=self.collector.egress_fetcher,
                warp_mode=self.warp_mode,
            )
            with self.lock:
                self.diagnostics_data = data
            # On POSIX (Linux/macOS), if firewall check needs sudo password, offer the modal popup.
            if allow_sudo_retry and self.platform != "windows":
                for check in data.get("checks", []):
                    if isinstance(check, dict) and check.get("name") == "firewall":
                        cdata = check.get("data") if isinstance(check.get("data"), dict) else {}
                        if any(
                            isinstance(v, dict) and v.get("state") == "permission_denied"
                            for v in cdata.values()
                        ):
                            self._prompt_sudo_retry(
                                "sudo iptables/ip6tables -nL OUC_LEAKGUARD",
                                lambda: self._run_diagnostics_async(allow_sudo_retry=False),
                                title="Sudo password for firewall check",
                            )
                            return
            overall = str(data.get("overall", "unknown"))
            level = "ok" if overall == "ok" else ("warn" if overall == "warn" else "error")
            self.add_activity(level, f"Diagnostics finished: {overall}")
            self.set_status(f"Diagnostics: {overall}", level, 5.0)

        self._run_action_async("Running diagnostics", task)

    def action_export_report(self) -> None:
        def task() -> None:
            t0 = time.monotonic()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            out_path = self.paths.state_dir / f"sethop-report-{stamp}.zip"
            snap = self.collector.last_snapshot.to_dict() if self.collector.last_snapshot else None
            res = build_report(
                self.paths,
                output_path=out_path,
                config=self.config,
                snapshot=snap,
                diagnostics_data=self.diagnostics_data,
                include_logs=True,
            )
            lines = [
                f"Report saved: {res['path']}",
                f"Format: {res['format']} ({len(res['files'])} files)",
                "Uploaded: false (never uploaded automatically)",
                "Redacted:",
                *[f"  - {item}" for item in res["privacy"]["redacted_fields"]],
            ]
            self._record_command(
                "Export redacted report",
                "sethop report",
                0,
                "\n".join(lines),
                "",
                None,
                time.monotonic() - t0,
            )
            self.add_activity("ok", f"Report exported -> {out_path.name}")
            self.set_status(f"Report saved: {out_path}", "ok", 7.0)

        self._run_action_async("Exporting redacted report", task)

    def action_open_help(self) -> None:
        self.view = "help"
        self.scroll_offset = 0
        self._needs_full_clear = True

    def action_open_output(self) -> None:
        if self.last_command is None:
            self.set_status("No command output yet — run [d] Doctor or [h] Hop", "info", 3.5)
            return
        self.view = "output"
        self.scroll_offset = 0
        self._needs_full_clear = True

    def action_copy(self) -> None:
        if self.view == "output" and self.last_command is not None:
            text = self.last_command.output
        elif self.view == "diagnostics" and self.diagnostics_data is not None:
            cmd = None
            for check in self.diagnostics_data.get("checks", []):
                if isinstance(check, dict) and isinstance(check.get("data"), dict):
                    cmd = check["data"].get("apply_command")
                    if cmd:
                        break
            text = str(cmd) if cmd else json.dumps(self.diagnostics_data, indent=2, sort_keys=True)
        elif self.view == "logs":
            text = "\n".join(self.log_tail_lines if self.logs_tab == "opencode" else [f"{e.timestamp} {e.level} {e.message}" for e in self.activity])
        else:
            text = self.egress_ip or f"{self.proxy_host}:{self.proxy_port}"
        ok, msg = copy_to_clipboard(text, platform=self.platform)
        self.set_status(msg, "ok" if ok else "warn", 3.0)

    def _jump_search_match(self, delta: int) -> None:
        if not self.search_query:
            return
        lines = self.log_tail_lines if self.logs_tab == "opencode" else [f"{e.timestamp}  {e.level:<5}  {e.message}" for e in reversed(list(self.activity))]
        _, matches = filter_log_lines(lines, self.search_query)
        if not matches:
            self.set_status("No matches", "warn", 2.0)
            return
        self.search_match_count = len(matches)
        self.search_match_index = (self.search_match_index + delta) % len(matches)
        self.scroll_offset = max(0, matches[self.search_match_index] - 2)
        self.follow_tail = False
        self.set_status(f"Match {self.search_match_index + 1}/{len(matches)}", "info", 2.0)

    def handle_key(self, key: object) -> None:
        if not key:
            return
        name = getattr(key, "name", None)
        ch = str(key)
        low = ch.lower() if not name else ""

        # Masked password modal intercepts ALL keys (never leaks chars to hotkeys).
        if self._password_prompt is not None:
            if name == "KEY_ESCAPE":
                on_cancel = self._password_on_cancel
                self._clear_password_prompt()
                if on_cancel is not None:
                    on_cancel()
            elif name == "KEY_ENTER" or ch in ("\r", "\n"):
                pw = self._password_buf
                on_submit = self._password_on_submit
                self._clear_password_prompt()
                if on_submit is not None:
                    on_submit(pw)
                del pw
            elif name == "KEY_BACKSPACE" or ch in ("\x7f", "\b"):
                self._password_buf = self._password_buf[:-1]
            elif ch and len(ch) == 1 and ord(ch) >= 32:
                self._password_buf += ch
            return

        if self.pending_confirm is not None:
            _, callback = self.pending_confirm
            if low == "y" or name == "KEY_ENTER":
                self.pending_confirm = None
                callback()
            elif low == "n" or name == "KEY_ESCAPE":
                self.pending_confirm = None
                self.set_status("Cancelled", "info", 2.0)
            return

        # Active incremental search input in logs view
        if self.view == "logs" and self.search_active:
            if name == "KEY_ESCAPE":
                self.search_active = False
                self.search_query = ""
                self.search_match_count = 0
            elif name == "KEY_ENTER" or ch in ("\r", "\n"):
                self.search_active = False
                self._jump_search_match(0)
            elif name == "KEY_BACKSPACE" or ch in ("\x7f", "\b"):
                self.search_query = self.search_query[:-1]
            elif ch and len(ch) == 1 and ord(ch) >= 32:
                self.search_query += ch
            return

        if self.view != "main":
            if name == "KEY_ESCAPE" or low == "q" or (self.view == "help" and ch == "?"):
                self.view = "main"
                self.scroll_offset = 0
                self._needs_full_clear = True
            elif name == "KEY_UP" or low == "k":
                self.scroll_offset = max(0, self.scroll_offset - 1)
                self.follow_tail = False
            elif name == "KEY_DOWN" or low == "j":
                self.scroll_offset += 1
            elif name == "KEY_PGUP":
                self.scroll_offset = max(0, self.scroll_offset - 10)
                self.follow_tail = False
            elif name == "KEY_PGDOWN":
                self.scroll_offset += 10
            elif name == "KEY_HOME" or ch == "g":
                self.scroll_offset = 0
                self.follow_tail = False
            elif name == "KEY_END" or ch == "G":
                self.scroll_offset = 10**6
            elif ch == self.keymap.get("copy", "y"):
                self.action_copy()
            elif self.view == "diagnostics" and ch == self.keymap.get("report", "E"):
                self.action_export_report()
            elif self.view == "logs" and ch == self.keymap.get("search", "/"):
                self.search_active = True
                self.search_query = ""
            elif self.view == "logs" and ch == self.keymap.get("follow", "F"):
                self.follow_tail = not self.follow_tail
                self.set_status(f"Follow tail: {'on' if self.follow_tail else 'off'}", "info", 2.0)
            elif self.view == "logs" and ch == "n":
                self._jump_search_match(1)
            elif self.view == "logs" and ch == "N":
                self._jump_search_match(-1)
            elif name == "KEY_TAB" and self.view == "logs":
                self.logs_tab = "opencode" if self.logs_tab == "activity" else "activity"
                self.scroll_offset = 0
                self._needs_full_clear = True
            elif low == self.keymap.get("refresh", "r"):
                if self.view == "diagnostics":
                    self._run_diagnostics_async()
                else:
                    self.action_refresh()
            return

        # Main view navigation
        if name == "KEY_RIGHT" or name == "KEY_TAB":
            self.selected_action = (self.selected_action + 1) % len(self.quick_actions)
            return
        if name == "KEY_LEFT" or name == "KEY_BTAB":
            self.selected_action = (self.selected_action - 1) % len(self.quick_actions)
            return
        if ch == "]":
            idx = PANEL_ORDER.index(self.focused_panel)
            self.focused_panel = PANEL_ORDER[(idx + 1) % len(PANEL_ORDER)]
            return
        if ch == "[":
            idx = PANEL_ORDER.index(self.focused_panel)
            self.focused_panel = PANEL_ORDER[(idx - 1) % len(PANEL_ORDER)]
            return
        if name == "KEY_ENTER" or ch in ("\r", "\n"):
            getattr(self, self.quick_actions[self.selected_action].handler_name)()
            return
        if name == "KEY_ESCAPE" or ch == self.keymap.get("quit", "q"):
            self.running = False
            return

        action_name = self._key_dispatch.get(ch) or self._key_dispatch.get(low)
        if action_name == "hop":
            self.action_hop()
        elif action_name == "doctor":
            self.action_doctor()
        elif action_name == "diagnostics":
            self.action_open_diagnostics()
        elif action_name == "report":
            self.action_export_report()
        elif action_name == "toggle":
            self.action_toggle()
        elif action_name == "connect":
            self.action_connect()
        elif action_name == "disconnect":
            self.action_disconnect()
        elif action_name == "fix_proxy":
            self.action_fix_proxy()
        elif action_name == "start_services":
            self.action_start_services()
        elif action_name == "stop_services":
            self.action_stop_services()
        elif action_name == "refresh":
            self.action_refresh()
        elif action_name == "logs":
            self.action_open_logs()
        elif action_name == "analytics":
            self.action_open_analytics()
        elif action_name == "output":
            self.action_open_output()
        elif action_name == "help":
            self.action_open_help()
        elif action_name == "copy":
            self.action_copy()
        elif action_name == "pause":
            self.paused = not self.paused
            state = "paused" if self.paused else "resumed"
            self.set_status(f"Auto-refresh {state}", "info", 3.0)
            self.add_activity("info", f"Auto-refresh {state}")
        elif ch in ("+", "="):
            self.refresh_interval = min(30.0, self.refresh_interval + 1.0)
            self.set_status(f"Refresh interval: {int(self.refresh_interval)}s", "info", 2.5)
        elif ch in ("-", "_"):
            self.refresh_interval = max(1.0, self.refresh_interval - 1.0)
            self.set_status(f"Refresh interval: {int(self.refresh_interval)}s", "info", 2.5)

    def _read_csi_mouse(self) -> Optional[MouseEvent]:
        if self.term is None:
            return None
        buf: List[str] = []
        for _ in range(32):
            nxt = self.term.inkey(timeout=0.05, esc_delay=0.01)
            if not nxt:
                return None
            s = str(nxt)
            buf.append(s)
            if len(s) == 1 and (s.isalpha() or s == "~"):
                break
        return parse_sgr_mouse("".join(buf))

    def handle_mouse(self, ev: MouseEvent) -> None:
        if self._password_prompt is not None:
            return
        if not ev.pressed:
            return
        if ev.button == 64:
            if self.view != "main":
                self.scroll_offset = max(0, self.scroll_offset - 3)
                self.follow_tail = False
            else:
                self.activity_scroll = max(0, self.activity_scroll - 2)
            return
        if ev.button == 65:
            if self.view != "main":
                self.scroll_offset += 3
            else:
                self.activity_scroll += 2
            return
        if ev.button == 2:
            if self.pending_confirm is not None:
                self.pending_confirm = None
                self.set_status("Cancelled", "info", 2.0)
            elif self.view != "main":
                self.view = "main"
                self.scroll_offset = 0
                self._needs_full_clear = True
            return
        if ev.button != 0:
            return
        target: Optional[str] = None
        for box in reversed(self.hit_boxes):
            if box.row == ev.row and box.col_start <= ev.col <= box.col_end:
                target = box.action
                break
        if not target:
            return
        if self.pending_confirm is not None:
            _, callback = self.pending_confirm
            if target == "confirm_yes":
                self.pending_confirm = None
                callback()
            elif target == "confirm_no":
                self.pending_confirm = None
                self.set_status("Cancelled", "info", 2.0)
            return
        if target == "back":
            self.view = "main"
            self.scroll_offset = 0
            self._needs_full_clear = True
        elif target == "toggle_pause":
            self.paused = not self.paused
        elif target == "tab:activity":
            self.logs_tab = "activity"
            self.scroll_offset = 0
            self._needs_full_clear = True
        elif target == "tab:opencode":
            self.logs_tab = "opencode"
            self.scroll_offset = 0
            self._needs_full_clear = True
        elif target == "open_activity_logs":
            self.logs_tab = "activity"
            self.action_open_logs()
        elif target == "open_opencode_logs":
            self.logs_tab = "opencode"
            self.action_open_logs()
        elif target.startswith("action:"):
            idx = int(target.split(":", 1)[1])
            if 0 <= idx < len(self.quick_actions):
                self.selected_action = idx
                getattr(self, self.quick_actions[idx].handler_name)()

    def draw(self) -> None:
        if self.term is None:
            return
        w = max(44, min(140, self.term.width))
        h = max(16, self.term.height)
        lines = self.render_frame(w, h)
        size_changed = (self.term.width, self.term.height) != self._last_size
        view_changed = self.view != self._last_view
        buf: List[str] = []
        if self._needs_full_clear or size_changed or view_changed:
            buf.append(self.term.clear)
            self._needs_full_clear = False
            self._last_size = (self.term.width, self.term.height)
            self._last_view = self.view
        else:
            buf.append(self.term.home)
        max_lines = max(1, self.term.height)
        for idx, line in enumerate(lines[:max_lines]):
            buf.append(line + self.term.clear_eol)
            if idx < max_lines - 1:
                buf.append("\n")
        buf.append(self.term.clear_eos)
        sys.stdout.write("".join(buf))
        sys.stdout.flush()

    def close(self) -> None:
        self.notifier.close()
        if self._owns_collector:
            self.collector.close()

    def run(self) -> int:
        vt_ok = theme.enable_windows_vt()
        if not vt_ok:
            theme.set_color_enabled(False)
        if self.term is None:
            term_cls = _load_blessed_terminal()
            self.term = term_cls() if term_cls is not None else None
        if self.term is None:
            print(
                "Note: 'blessed' is not installed; falling back to --once snapshot.",
                file=sys.stderr,
            )
            print(self.render_once())
            self.close()
            return 0

        self.start_background_refresh(force_egress=True)
        try:
            with self.term.fullscreen(), self.term.cbreak(), self.term.hidden_cursor():
                if vt_ok:
                    sys.stdout.write("\x1b[?1000h\x1b[?1006h")
                    sys.stdout.flush()
                try:
                    self.draw()
                    while self.running:
                        now = time.monotonic()
                        if not self.paused and (now - self.last_refresh_at) >= self.refresh_interval:
                            self.start_background_refresh(force_egress=False)
                        poll_timeout = 0.12 if (self.busy_action or self.refreshing) else 0.5
                        key = self.term.inkey(timeout=poll_timeout, esc_delay=0.05)
                        if key:
                            if str(key) == "\x1b[":
                                mouse_ev = self._read_csi_mouse()
                                if mouse_ev is not None:
                                    self.handle_mouse(mouse_ev)
                            else:
                                self.handle_key(key)
                        if self.busy_action or self.refreshing:
                            self.spin_idx += 1
                        if self.running:
                            self.draw()
                except KeyboardInterrupt:
                    self.running = False
                finally:
                    if vt_ok:
                        sys.stdout.write("\x1b[?1006l\x1b[?1000l")
                        sys.stdout.flush()
        finally:
            self.close()
        print(theme.style("Dashboard closed.", "ok"))
        return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="sethop-dash",
        description="Interactive terminal dashboard and headless collector for sethop",
    )
    parser.add_argument("--once", action="store_true", help="Print a single status snapshot and exit")
    parser.add_argument("--json", action="store_true", help="Print a schema-versioned JSON snapshot (no blessed)")
    parser.add_argument("--watch", nargs="?", const=-1.0, default=None, type=float, metavar="SEC", help="Stream JSONL snapshots on stdout")
    parser.add_argument("--metrics", nargs="?", const="127.0.0.1:9100", default=None, metavar="HOST:PORT", help="Serve Prometheus /metrics and /healthz")
    parser.add_argument("--web", nargs="?", const="127.0.0.1:9190", default=None, metavar="HOST:PORT", help="Launch pixel-cyber local web dashboard in background (default: 127.0.0.1:9190)")
    parser.add_argument("--web-stop", action="store_true", help="Stop the background local web dashboard")
    parser.add_argument("--web-status", action="store_true", help="Show status and URL of the background local web dashboard")
    parser.add_argument("--foreground", action="store_true", help="Keep --web running in the foreground instead of detaching")
    parser.add_argument("--open", action="store_true", dest="open_browser", help="Open the local web dashboard URL in your default browser")
    parser.add_argument("--agent", action="store_true", help="Run explicit local collector agent over Unix socket / token TCP")
    parser.add_argument("--attach", action="store_true", help="Attach TUI to a running local --agent (falls back if absent)")
    parser.add_argument("--refresh", type=float, default=None, metavar="SEC", help="Auto-refresh interval (1-30s)")
    parser.add_argument("--config", type=Path, default=None, help="Path to config.toml override")
    parser.add_argument("--profile", default=None, help="Named profile from config.toml to merge")
    parser.add_argument("--theme", choices=list(theme.THEME_NAMES), default=None, help="UI theme override")
    parser.add_argument("--no-color", action="store_true", help="Disable ANSI colors")
    return parser.parse_args(argv)


def _run_watch(collector: Collector, interval: float) -> int:
    stop = threading.Event()

    def _handle_sig(signum: int, frame: object) -> None:
        stop.set()

    prev_int = signal.getsignal(signal.SIGINT)
    prev_term = signal.getsignal(signal.SIGTERM) if hasattr(signal, "SIGTERM") else None
    try:
        signal.signal(signal.SIGINT, _handle_sig)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_sig)
    except ValueError:
        pass
    try:
        first = True
        while not stop.is_set():
            try:
                snap = collector.refresh(force_egress=first)
                first = False
                sys.stdout.write(json.dumps(snap.to_dict(), sort_keys=True) + "\n")
                sys.stdout.flush()
            except Exception as exc:
                print(f"sethop: refresh error: {exc}", file=sys.stderr)
            if stop.wait(interval):
                break
    finally:
        try:
            signal.signal(signal.SIGINT, prev_int)
            if prev_term is not None and hasattr(signal, "SIGTERM"):
                signal.signal(signal.SIGTERM, prev_term)
        except ValueError:
            pass
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)

    # Handle detached web lifecycle before acquiring Collector/writer.lock.
    if args.web_stop or args.web_status or (args.web is not None and not args.foreground):
        from ..web_server import start_web_daemon, stop_web_daemon, web_daemon_status

        paths = Paths.resolve(config_path=args.config)
        if args.web_stop:
            rc, msg = stop_web_daemon(paths)
            if args.json:
                print(json.dumps({"ok": rc == 0, "message": msg}, sort_keys=True))
            else:
                print(msg)
            return rc
        if args.web_status:
            st = web_daemon_status(paths)
            if args.json:
                print(json.dumps(st, indent=2, sort_keys=True))
            elif st["running"]:
                print(f"sethop web dashboard running (PID {st['pid']}): {st['url']}")
                print("Stop anytime with: sethop web stop")
            else:
                print("sethop web dashboard is not running")
            return 0 if st["running"] else 1
        rc, st = start_web_daemon(
            paths,
            bind=args.web,
            refresh_interval=args.refresh,
            open_browser=args.open_browser,
            config_path=args.config,
            profile=args.profile,
            theme=args.theme,
        )
        if args.json:
            print(json.dumps(st, indent=2, sort_keys=True))
        elif rc == 0:
            if st.get("warning"):
                print(f"sethop: {st['warning']}", file=sys.stderr)
            label = "already running" if st.get("reused") else "running in background"
            print(f"sethop pixel-cyber web dashboard ({label}, PID {st['pid']}): {st['url']}")
            print("You can close this terminal — stop anytime with: sethop web stop")
        else:
            print(f"sethop: {st.get('error', 'failed to start web dashboard')}", file=sys.stderr)
        return rc

    # Headless, web (foreground) & agent modes never import blessed.
    if args.json or args.watch is not None or args.metrics is not None or args.web is not None or args.agent:
        paths = Paths.resolve(config_path=args.config)
        cli_overrides: Dict[str, Any] = {}
        if args.refresh is not None:
            cli_overrides.setdefault("collector", {})["refresh_interval"] = float(args.refresh)
        if args.theme is not None:
            cli_overrides.setdefault("ui", {})["theme"] = args.theme
        cfg = load_config(paths=paths, config_path=args.config, profile=args.profile, cli_overrides=cli_overrides or None)
        for err_msg in cfg.errors:
            print(f"sethop: config error: {err_msg}", file=sys.stderr)
        for warn_msg in cfg.warnings:
            print(f"sethop: config warning: {warn_msg}", file=sys.stderr)
        interval = max(1.0, min(30.0, float(cfg.get("collector", "refresh_interval", 2.0))))
        if args.watch is not None and args.watch > 0:
            interval = max(0.5, min(300.0, float(args.watch)))

        with Collector(paths=paths, config=cfg, script_dir=Path(__file__).resolve().parent, acquire_lock=True) as collector:
            if collector.read_only:
                print(f"sethop: {collector.writer_status}", file=sys.stderr)
            if args.json:
                snap = collector.refresh(force_egress=True)
                print(json.dumps(snap.to_dict(), indent=2, sort_keys=True))
                return 0
            if args.watch is not None:
                return _run_watch(collector, interval)
            if args.agent:
                return run_agent(collector, paths, refresh_interval=interval)
            if args.web is not None:
                from ..web_server import serve_web

                def _announce_web(url: str) -> None:
                    print(f"sethop pixel-cyber web dashboard: {url}", file=sys.stderr)

                return serve_web(
                    collector,
                    bind=args.web,
                    refresh_interval=interval,
                    open_browser=args.open_browser,
                    on_started=_announce_web,
                )
            from ..metrics import serve_metrics

            def _announce(host: str, port: int) -> None:
                print(f"sethop metrics listening on http://{host}:{port}/metrics", file=sys.stderr)

            return serve_metrics(collector, bind=args.metrics, refresh_interval=interval, on_started=_announce)

    if args.no_color or os.environ.get("NO_COLOR") is not None:
        theme.set_color_enabled(False)
    elif not sys.stdout.isatty() and args.once:
        theme.set_color_enabled(False)

    if args.theme:
        theme.set_theme(args.theme)

    dash = Dashboard(
        refresh_interval=args.refresh,
        config_path=args.config,
        profile=args.profile,
        attach=args.attach,
    )
    if args.once:
        try:
            print(dash.render_once())
        finally:
            dash.close()
        return 0
    return dash.run()


__all__ = ["Dashboard", "main", "parse_args"]
