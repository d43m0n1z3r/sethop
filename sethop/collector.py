"""Unified parallel collector, caching, snapshot model, and single-writer lock."""

from __future__ import annotations

import concurrent.futures
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from . import __version__
from .config import ConfigResult, load_config
from .history import HistoryStore, load_state, next_quota_reset, save_state
from .logscan import LogCursor, LogScanResult, LogScanner
from .paths import Paths
from .probes import (
    ConnectorFn,
    EgressFetcherFn,
    EgressResult,
    GuardStateResult,
    ResolvedPaths,
    RunnerFn,
    ServiceInfo,
    WarpStatusResult,
    check_guard_state,
    check_mode,
    check_proxy_port,
    check_services,
    check_services_specs,
    parse_warp_settings,
    parse_warp_status,
    probe_egress_ip,
    query_systemd_unit,
    resolve_runtime_paths,
    warp_cmd,
)
from .util import run_cmd

SNAPSHOT_SCHEMA_VERSION = 1

try:
    import fcntl as _fcntl
except ImportError:  # Windows
    _fcntl = None  # type: ignore[assignment]

try:
    import msvcrt as _msvcrt  # type: ignore[import-not-found]
except ImportError:  # POSIX
    _msvcrt = None  # type: ignore[assignment]


class WriterLock:
    """Non-blocking single-writer advisory lock for history/state ownership."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = Path(lock_path)
        self._fh = None
        self.owned = False

    def acquire(self) -> bool:
        if self.owned:
            return True
        try:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = self.lock_path.open("a+b")
        except OSError:
            return False
        try:
            if _fcntl is not None:
                _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            elif _msvcrt is not None:
                fh.seek(0)
                _msvcrt.locking(fh.fileno(), _msvcrt.LK_NBLCK, 1)
            fh.seek(0)
            fh.truncate()
            fh.write(f"{os.getpid()}\n".encode("ascii"))
            fh.flush()
            self._fh = fh
            self.owned = True
            return True
        except OSError:
            try:
                fh.close()
            except OSError:
                pass
            return False

    def release(self) -> None:
        fh = self._fh
        self._fh = None
        was_owned = self.owned
        self.owned = False
        if fh is None:
            return
        try:
            if was_owned:
                if _fcntl is not None:
                    _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
                elif _msvcrt is not None:
                    fh.seek(0)
                    _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass

    def __enter__(self) -> "WriterLock":
        self.acquire()
        return self

    def __exit__(self, *args: object) -> None:
        self.release()


@dataclass
class Snapshot:
    schema_version: int = SNAPSHOT_SCHEMA_VERSION
    sethop_version: str = __version__
    timestamp: str = ""
    timestamp_epoch: float = 0.0
    platform: str = ""
    mode: str = "unknown"
    mode_detail: str = ""
    proxy_host: str = "127.0.0.1"
    proxy_port: int = 40000
    proxy_open: Optional[bool] = None
    warp_status: str = "unknown"
    warp_detail: str = ""
    warp_mode: str = ""
    warp_protocol: str = ""
    egress_ip: str = ""
    egress_meta: str = ""
    egress_latency_ms: Optional[int] = None
    uptime_seconds: Optional[float] = None
    services: List[ServiceInfo] = field(default_factory=list)
    rotation_count: int = 0
    guard_hops: Optional[int] = None
    guard_burnt_count: int = 0
    last_hop_ts: Optional[str] = None
    last_hop_duration_s: Optional[float] = None
    quota_hit_count: int = 0
    last_quota_hit: Optional[str] = None
    last_quota_ts: Optional[str] = None
    opencode_log_file: Optional[str] = None
    refresh_duration_ms: int = 0
    read_only: bool = False
    writer_status: str = "owner"
    heal_actions_total: Dict[str, int] = field(default_factory=dict)
    reset_countdown: Dict[str, Any] = field(default_factory=dict)
    backend: str = "warp"
    rootless: bool = False
    shim_kind: str = "none"
    pool_healthy: int = 0
    pool_total: int = 0
    active_endpoint: str = ""
    proxy_daemon_running: bool = False
    desktop_installed: bool = False
    desktop_wrapped: bool = False
    desktop_running: bool = False
    desktop_commands: bool = False
    desktop_detail: str = ""
    probe_errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "sethop_version": self.sethop_version,
            "timestamp": self.timestamp,
            "timestamp_epoch": round(self.timestamp_epoch, 3),
            "platform": self.platform,
            "mode": self.mode,
            "mode_detail": self.mode_detail,
            "proxy": {
                "host": self.proxy_host,
                "port": self.proxy_port,
                "open": self.proxy_open,
            },
            "warp": {
                "status": self.warp_status,
                "detail": self.warp_detail,
                "mode": self.warp_mode,
                "protocol": self.warp_protocol,
                "egress_ip": self.egress_ip,
                "egress_meta": self.egress_meta,
                "egress_latency_ms": self.egress_latency_ms,
                "uptime_seconds": round(self.uptime_seconds, 1) if self.uptime_seconds is not None else None,
            },
            "services": [s.to_dict() for s in self.services],
            "telemetry": {
                "rotation_count": self.rotation_count,
                "guard_hops": self.guard_hops,
                "guard_burnt_count": self.guard_burnt_count,
                "last_hop_ts": self.last_hop_ts,
                "last_hop_duration_s": self.last_hop_duration_s,
                "quota_hit_count": self.quota_hit_count,
                "last_quota_hit": self.last_quota_hit,
                "last_quota_ts": self.last_quota_ts,
                "opencode_log_file": self.opencode_log_file,
                "reset_countdown": dict(self.reset_countdown),
            },
            "heal_actions_total": dict(self.heal_actions_total),
            "collector": {
                "refresh_duration_ms": self.refresh_duration_ms,
                "read_only": self.read_only,
                "writer_status": self.writer_status,
                "probe_errors": list(self.probe_errors),
            },
            "backend": {
                "name": self.backend,
                "rootless": self.rootless,
                "shim_kind": self.shim_kind,
                "pool_healthy": self.pool_healthy,
                "pool_total": self.pool_total,
                "active_endpoint": self.active_endpoint,
                "proxy_daemon_running": self.proxy_daemon_running,
            },
            "desktop": {
                "installed": self.desktop_installed,
                "wrapped": self.desktop_wrapped,
                "running": self.desktop_running,
                "commands_installed": self.desktop_commands,
                "detail": self.desktop_detail,
            },
        }


EventCallback = Callable[[str, Dict[str, Any]], None]


class Collector:
    """Thread-safe parallel status collector with caching and single-writer ownership."""

    def __init__(
        self,
        paths: Optional[Paths] = None,
        config: Optional[ConfigResult] = None,
        script_dir: Optional[Path] = None,
        env: Optional[Mapping[str, str]] = None,
        runner: RunnerFn = run_cmd,
        connector: Optional[ConnectorFn] = None,
        egress_fetcher: Optional[EgressFetcherFn] = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        acquire_lock: bool = True,
        on_event: Optional[EventCallback] = None,
    ) -> None:
        self.env = dict(os.environ if env is None else env)
        self.paths = paths or Paths.resolve(env=self.env)
        self.config = config or load_config(paths=self.paths, env=self.env)
        self.script_dir = Path(script_dir) if script_dir is not None else Path.cwd()
        self.runner = runner
        self.connector = connector
        self.egress_fetcher = egress_fetcher
        self._clock = clock
        self._wall_clock = wall_clock
        self._on_event = on_event

        self.lock = threading.RLock()
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=int(self.config.get("collector", "max_workers", 6)),
            thread_name_prefix="sethop-probe",
        )

        # Single-writer ownership
        self._writer_lock = WriterLock(self.paths.writer_lock_file)
        if acquire_lock:
            owned = self._writer_lock.acquire()
            self.read_only = not owned
            self.writer_status = "owner" if owned else "read-only (writer lock held by another instance)"
        else:
            self.read_only = False
            self.writer_status = "unlocked"

        # Load persisted state & migrate legacy dashboard state once
        self._state, migrated = load_state(self.paths)
        cursor = LogCursor.from_dict(self._state.get("log_cursor"))
        self.log_scanner = LogScanner(
            cursor=cursor,
            patterns=self.config.get("quota", "patterns"),
            seed_bytes=int(self.config.get("history", "log_seed_bytes", 524288)),
        )
        self.history = HistoryStore(
            path=self.paths.history_file,
            enabled=bool(self.config.get("history", "enabled", True)),
            max_bytes=int(self.config.get("history", "max_bytes", 10 * 1024 * 1024)),
            max_files=int(self.config.get("history", "max_files", 5)),
            retention_days=int(self.config.get("history", "retention_days", 30)),
            writable=not self.read_only,
            clock=self._wall_clock,
        )

        # Caches
        self._cached_paths: Optional[ResolvedPaths] = None
        self._cached_paths_key: Optional[Tuple[Any, ...]] = None
        self._cached_settings: Optional[Tuple[str, str]] = None
        self._last_warp_status_for_settings: Optional[str] = None
        self._last_proxy_open_for_settings: Optional[bool] = None

        # Dynamic state
        self.proxy_host = str(self.config.get("collector", "proxy_host", "127.0.0.1"))
        self.proxy_port = int(self.config.get("collector", "proxy_port", 40000))
        self.egress_ttl = float(self.config.get("collector", "egress_ttl", 30.0))
        self.probe_timeout = float(self.config.get("collector", "probe_timeout", 4.0))
        self.egress_timeout = float(self.config.get("collector", "egress_timeout", 3.0))

        self.mode = "unknown"
        self.mode_detail = ""
        self.proxy_open: Optional[bool] = None
        self.warp_status = "unknown"
        self.warp_detail = ""
        self.warp_mode = ""
        self.warp_protocol = ""
        self.egress_ip = ""
        self.egress_meta = ""
        self.egress_latency_ms: Optional[int] = None
        self.last_egress_check = 0.0
        self.connected_since: Optional[float] = None
        self.services: List[ServiceInfo] = []
        self._prev_service_states: Dict[str, str] = {}

        self.rotation_count = int(self._state.get("rotation_count", 0) or 0)
        self.last_hop_ts: Optional[str] = self._state.get("last_hop_ts")
        self.last_hop_duration_s: Optional[float] = self._state.get("last_hop_duration_s")
        self.guard_hops: Optional[int] = None
        self.guard_burnt_count = int(self._state.get("last_burnt_count", 0) or 0)
        self.guard_burnt_entries: Tuple[str, ...] = ()
        self.quota_hit_count = self.log_scanner.cursor.cumulative_hits
        self.last_quota_hit = self.log_scanner.cursor.last_quota_hit
        self.last_quota_ts = self.log_scanner.cursor.last_quota_ts
        self.opencode_log_file: Optional[Path] = None
        self.log_tail_lines: List[str] = []
        self.heal_actions_total: Dict[str, int] = dict(self._state.get("heal_actions_total") or {})

        self.last_refresh_at = 0.0
        self.last_refresh_wall = 0.0
        self.last_refresh_duration_ms = 0
        self.last_snapshot: Optional[Snapshot] = None

        self._closed = False

        if migrated and not self.read_only:
            self._persist_state()

    # ------------------------------------------------------------------ caching
    def _paths_cache_key(self) -> Tuple[Any, ...]:
        shim = self.paths.opencode_shim
        manifest = self.paths.manifest_file
        try:
            manifest_mtime = manifest.stat().st_mtime_ns if manifest.exists() else 0
        except OSError:
            manifest_mtime = 0
        try:
            shim_present = shim.exists() or shim.is_symlink()
        except OSError:
            shim_present = False
        return (self.env.get("PATH", ""), manifest_mtime, shim_present, str(self.script_dir))

    def resolved_paths(self, force: bool = False) -> ResolvedPaths:
        key = self._paths_cache_key()
        with self.lock:
            if not force and self._cached_paths is not None and self._cached_paths_key == key:
                return self._cached_paths
        resolved = resolve_runtime_paths(self.paths, script_dir=self.script_dir, env=self.env)
        with self.lock:
            self._cached_paths = resolved
            self._cached_paths_key = key
        return resolved

    def invalidate_paths_cache(self) -> None:
        with self.lock:
            self._cached_paths = None
            self._cached_paths_key = None

    def invalidate_settings_cache(self) -> None:
        with self.lock:
            self._cached_settings = None

    # ------------------------------------------------------------------- events
    def _emit(self, event_type: str, data: Dict[str, Any], persist: bool = True) -> None:
        if persist and not self.read_only:
            self.history.append(event_type, data)
        if self._on_event is not None:
            try:
                self._on_event(event_type, data)
            except Exception:
                pass

    def _persist_state(self) -> None:
        if self.read_only:
            return
        with self.lock:
            self._state["rotation_count"] = self.rotation_count
            self._state["last_hop_ts"] = self.last_hop_ts
            self._state["last_hop_duration_s"] = self.last_hop_duration_s
            self._state["quota_hits_total"] = self.quota_hit_count
            self._state["last_burnt_count"] = self.guard_burnt_count
            self._state["heal_actions_total"] = dict(self.heal_actions_total)
            self._state["log_cursor"] = self.log_scanner.cursor.to_dict()
            state_copy = dict(self._state)
        save_state(self.paths, state_copy)

    def record_hop(
        self,
        ok: bool,
        duration_s: float,
        attempts: int = 1,
        pre_ip: str = "",
        post_ip: str = "",
        verified: Optional[bool] = None,
        burnt: bool = False,
        error: str = "",
    ) -> None:
        now_wall = self._wall_clock()
        ts_str = datetime.fromtimestamp(now_wall).strftime("%H:%M:%S")
        with self.lock:
            if ok:
                self.rotation_count += 1
                self.last_hop_ts = ts_str
            self.last_hop_duration_s = round(duration_s, 3)
            self.last_egress_check = 0.0
            self._state["hops_total"] = int(self._state.get("hops_total", 0) or 0) + 1
        self._emit(
            "hop",
            {
                "ok": ok,
                "duration_s": round(duration_s, 3),
                "attempts": attempts,
                "pre_ip": pre_ip,
                "post_ip": post_ip,
                "verified": verified if verified is not None else ok,
                "burnt": burnt,
                "error": error,
            },
        )
        self._persist_state()

    def record_heal_action(self, action: str, result: str, detail: str = "") -> None:
        key = f"{action}:{result}"
        with self.lock:
            self.heal_actions_total[key] = self.heal_actions_total.get(key, 0) + 1
        self._emit(
            "heal_attempt",
            {"action": action, "result": result, "detail": detail},
        )
        self._persist_state()

    # ------------------------------------------------------------------ refresh
    def refresh(self, force_egress: bool = False) -> Snapshot:
        t0 = self._clock()
        resolved = self.resolved_paths()

        # Submit independent probes in parallel on persistent executor.
        fut_proxy = self._executor.submit(
            check_proxy_port,
            self.proxy_host,
            self.proxy_port,
            0.35,
            self.connector,
        )
        fut_mode = self._executor.submit(
            check_mode,
            self.paths,
            resolved,
            self.runner,
            self.probe_timeout,
        )
        fut_guard = self._executor.submit(
            check_guard_state,
            self.paths.platform,
            resolved.guard_state_file,
        )
        log_dirs: List[Path] = []
        if resolved.opencode_log_dir is not None:
            log_dirs.append(resolved.opencode_log_dir)
        for d in self.paths.opencode_log_dirs:
            if d not in log_dirs:
                log_dirs.append(d)
        fut_logs = self._executor.submit(
            self.log_scanner.scan,
            log_dirs,
        )

        from .core import detect_shim_kind
        from .desktop import DesktopInfo, detect_desktop
        from .proxy import proxy_daemon_status

        fut_desktop = self._executor.submit(
            detect_desktop,
            self.paths,
            env=self.env,
            check_running=False,
            config=self.config,
        )

        backend_name = str(self.config.get("router", "backend", "warp") or "warp").lower()
        include_warp = bool(self.config.get("pool", "include_warp", True))
        rootless = bool(self.config.get("router", "rootless", False)) or (
            backend_name == "proxy" or (backend_name == "pool" and not include_warp)
        )
        is_warp_backend = backend_name == "warp" and not rootless
        shim_kind = detect_shim_kind(self.paths.opencode_shim)
        proxy_daemon_running = bool(proxy_daemon_status(self.paths).get("running"))

        # Linux systemd units run concurrently only for non-rootless WARP installs.
        svc_specs = check_services_specs(self.paths.platform) if is_warp_backend else []
        fut_svc_list = []
        fut_services = None
        if svc_specs:
            for label, key, unit, is_user in svc_specs:
                fut_svc_list.append(
                    self._executor.submit(
                        query_systemd_unit,
                        label,
                        key,
                        unit,
                        is_user,
                        self.runner,
                        self.probe_timeout,
                    )
                )
        elif is_warp_backend:
            fut_services = self._executor.submit(
                check_services,
                self.paths.platform,
                resolved.launchd_plist,
                self.runner,
                self.probe_timeout,
            )

        fut_warp = None
        if is_warp_backend and resolved.warp_cli and resolved.warp_cli.exists():
            fut_warp = self._executor.submit(
                warp_cmd,
                resolved.warp_cli,
                ("status",),
                self.probe_timeout,
                self.runner,
            )

        def _safe_future(fut, default, label: str):
            try:
                return fut.result()
            except Exception as exc:
                probe_errors.append(f"{label}: {exc}")
                return default

        probe_errors: List[str] = []
        proxy_ok: bool = bool(_safe_future(fut_proxy, False, "proxy_port"))
        mode, mode_detail = _safe_future(fut_mode, ("unknown", "probe error"), "mode")
        guard_res: GuardStateResult = _safe_future(fut_guard, GuardStateResult(), "guard_state")
        log_res: LogScanResult = _safe_future(
            fut_logs,
            LogScanResult(log_file=None, events=[], total_hits=self.quota_hit_count, last_quota_hit=self.last_quota_hit, last_quota_ts=self.last_quota_ts, tail_lines=self.log_tail_lines),
            "log_scan",
        )
        desktop_info: DesktopInfo = _safe_future(
            fut_desktop,
            DesktopInfo(platform=self.paths.platform, detail="probe error"),
            "desktop",
        )
        if fut_svc_list:
            services: List[ServiceInfo] = []
            for idx, f in enumerate(fut_svc_list):
                label, key, _, _ = svc_specs[idx]
                services.append(
                    _safe_future(f, ServiceInfo(label, key, "unknown", "probe error"), f"service:{key}")
                )
        else:
            services = _safe_future(fut_services, [], "services") if fut_services is not None else []
        if not is_warp_backend:
            services = [
                ServiceInfo(
                    label="proxy",
                    key="proxy",
                    state="active" if (proxy_ok or proxy_daemon_running) else "inactive",
                    note=f"{backend_name} (rootless)" if rootless else backend_name,
                )
            ]

        pool_healthy = 0
        pool_total = 0
        active_endpoint = ""
        if backend_name in ("proxy", "pool"):
            ep_names = list(self.config.get("pool", "endpoints", []) or [])
            if backend_name == "proxy":
                pool_total = 1 if str(self.config.get("router", "proxy_url", "") or "").strip() else 0
                pool_healthy = pool_total if proxy_ok else 0
                active_endpoint = "proxy" if pool_total else ""
            else:
                pool_total = len(ep_names)
                pool_healthy = pool_total if proxy_ok else 0
                active_endpoint = str(ep_names[0]) if ep_names else ""

        # Process WARP status & cached settings
        warp_res: WarpStatusResult
        if not is_warp_backend:
            warp_res = WarpStatusResult(
                "connected" if proxy_ok else "disconnected",
                f"{backend_name} backend" + (" (rootless)" if rootless else ""),
            )
            warp_mode = backend_name
            warp_protocol = "proxy"
            self._cached_settings = None
        elif fut_warp is None:
            warp_res = WarpStatusResult("not_installed", "warp-cli not found")
            warp_mode = ""
            warp_protocol = ""
            self._cached_settings = None
        else:
            rc, out, err_out, run_err = fut_warp.result()
            warp_res = parse_warp_status(rc, out, err_out, run_err)
            warp_mode = ""
            warp_protocol = ""
            if warp_res.status != "daemon_down":
                need_settings = (
                    self._cached_settings is None
                    or self._last_warp_status_for_settings != warp_res.status
                    or self._last_proxy_open_for_settings != proxy_ok
                )
                if need_settings:
                    s_rc, s_out, _, s_err = warp_cmd(
                        resolved.warp_cli,
                        ("settings",),
                        self.probe_timeout,
                        self.runner,
                    )
                    if not s_err and s_rc == 0 and s_out:
                        warp_mode, warp_protocol = parse_warp_settings(s_out)
                        self._cached_settings = (warp_mode, warp_protocol)
                    elif self._cached_settings is not None:
                        warp_mode, warp_protocol = self._cached_settings
                    self._last_warp_status_for_settings = warp_res.status
                    self._last_proxy_open_for_settings = proxy_ok
                else:
                    warp_mode, warp_protocol = self._cached_settings or ("", "")
            else:
                self._cached_settings = None
                self._last_warp_status_for_settings = warp_res.status
                self._last_proxy_open_for_settings = proxy_ok

        # Egress probe (TTL cached unless forced or ToS fallback)
        now = self._clock()
        status = warp_res.status
        detail = warp_res.detail
        egress_ip = self.egress_ip
        egress_meta = self.egress_meta
        egress_latency_ms = self.egress_latency_ms
        probed_already = False

        if status == "tos_required" and proxy_ok:
            eg = probe_egress_ip(
                self.proxy_host,
                self.proxy_port,
                via_proxy=True,
                timeout=self.egress_timeout,
                fetcher=self.egress_fetcher,
            )
            if eg.ip and eg.warp_flag in ("on", "plus"):
                status = "connected"
                detail = eg.meta
                egress_ip = eg.ip
                egress_meta = eg.meta
                egress_latency_ms = eg.latency_ms
                self.last_egress_check = now
                probed_already = True

        if not probed_already:
            if status == "connected":
                if (
                    force_egress
                    or self.last_egress_check == 0.0
                    or (now - self.last_egress_check) >= self.egress_ttl
                    or not egress_ip
                ):
                    eg = probe_egress_ip(
                        self.proxy_host,
                        self.proxy_port,
                        via_proxy=bool(proxy_ok),
                        timeout=self.egress_timeout,
                        fetcher=self.egress_fetcher,
                    )
                    if not eg.ip and proxy_ok:
                        eg = probe_egress_ip(
                            self.proxy_host,
                            self.proxy_port,
                            via_proxy=False,
                            timeout=self.egress_timeout,
                            fetcher=self.egress_fetcher,
                        )
                    self.last_egress_check = now
                    if eg.ip:
                        egress_ip = eg.ip
                        egress_meta = eg.meta
                        egress_latency_ms = eg.latency_ms
                    elif warp_res.parsed_ip:
                        egress_ip = warp_res.parsed_ip
                        egress_meta = "from warp-cli"
                        egress_latency_ms = None
                elif warp_res.parsed_ip and not egress_ip:
                    egress_ip = warp_res.parsed_ip
            else:
                egress_ip = ""
                egress_meta = ""
                egress_latency_ms = None

        # Diff transitions and update state atomically
        prev_warp = self.warp_status
        prev_burnt = self.guard_burnt_count
        state_dirty = bool(log_res.events or log_res.seeded or log_res.rotated or log_res.truncated)

        with self.lock:
            self.proxy_open = proxy_ok
            self.mode = mode
            self.mode_detail = mode_detail
            self.services = services
            self.warp_status = status
            self.warp_detail = detail
            self.warp_mode = warp_mode
            self.warp_protocol = warp_protocol
            self.egress_ip = egress_ip
            self.egress_meta = egress_meta
            self.egress_latency_ms = egress_latency_ms
            if status == "connected":
                if self.connected_since is None:
                    self.connected_since = now
            else:
                self.connected_since = None

            if guard_res.hops is not None:
                self.guard_hops = guard_res.hops
            if guard_res.burnt_count is not None:
                self.guard_burnt_count = guard_res.burnt_count
                self.guard_burnt_entries = guard_res.burnt_entries

            self.opencode_log_file = log_res.log_file
            self.quota_hit_count = log_res.total_hits
            self.last_quota_hit = log_res.last_quota_hit
            self.last_quota_ts = log_res.last_quota_ts
            self.log_tail_lines = log_res.tail_lines

            elapsed_ms = int((self._clock() - t0) * 1000)
            now_wall = self._wall_clock()
            self.last_refresh_at = self._clock()
            self.last_refresh_wall = now_wall
            self.last_refresh_duration_ms = elapsed_ms

            uptime = (now - self.connected_since) if self.connected_since is not None else None
            reset_info = next_quota_reset(
                str(self.config.get("quota", "reset_time_utc", "01:05")),
                now=now_wall,
            )

            snap = Snapshot(
                schema_version=SNAPSHOT_SCHEMA_VERSION,
                sethop_version=__version__,
                timestamp=datetime.fromtimestamp(now_wall, tz=timezone.utc).replace(microsecond=0).isoformat(),
                timestamp_epoch=now_wall,
                platform=self.paths.platform,
                mode=self.mode,
                mode_detail=self.mode_detail,
                proxy_host=self.proxy_host,
                proxy_port=self.proxy_port,
                proxy_open=self.proxy_open,
                warp_status=self.warp_status,
                warp_detail=self.warp_detail,
                warp_mode=self.warp_mode,
                warp_protocol=self.warp_protocol,
                egress_ip=self.egress_ip,
                egress_meta=self.egress_meta,
                egress_latency_ms=self.egress_latency_ms,
                uptime_seconds=uptime,
                services=list(self.services),
                rotation_count=self.rotation_count,
                guard_hops=self.guard_hops,
                guard_burnt_count=self.guard_burnt_count,
                last_hop_ts=self.last_hop_ts,
                last_hop_duration_s=self.last_hop_duration_s,
                quota_hit_count=self.quota_hit_count,
                last_quota_hit=self.last_quota_hit,
                last_quota_ts=self.last_quota_ts,
                opencode_log_file=str(self.opencode_log_file) if self.opencode_log_file else None,
                refresh_duration_ms=elapsed_ms,
                read_only=self.read_only,
                writer_status=self.writer_status,
                heal_actions_total=dict(self.heal_actions_total),
                reset_countdown=reset_info,
                backend=backend_name,
                rootless=rootless,
                shim_kind=shim_kind,
                pool_healthy=pool_healthy,
                pool_total=pool_total,
                active_endpoint=active_endpoint,
                proxy_daemon_running=proxy_daemon_running,
                desktop_installed=desktop_info.installed,
                desktop_wrapped=desktop_info.wrapped,
                desktop_running=desktop_info.running,
                desktop_commands=desktop_info.commands_installed,
                desktop_detail=desktop_info.detail,
                probe_errors=probe_errors,
            )
            self.last_snapshot = snap

        # Emit events outside the lock
        if prev_warp != "unknown" and prev_warp != status:
            self._emit("warp_transition", {"from": prev_warp, "to": status})

        for svc in services:
            prev_s = self._prev_service_states.get(svc.key)
            if prev_s is not None and prev_s != svc.state:
                self._emit(
                    "service_transition",
                    {"service": svc.key, "from": prev_s, "to": svc.state, "note": svc.note},
                )
            self._prev_service_states[svc.key] = svc.state

        if guard_res.burnt_count is not None and guard_res.burnt_count != prev_burnt:
            self._emit(
                "guard_update",
                {"burnt_count": guard_res.burnt_count, "hops": self.guard_hops},
            )
            state_dirty = True

        for ev in log_res.events:
            self._emit("quota_hit", ev.to_dict())

        if state_dirty and not self.read_only:
            self._persist_state()

        return snap

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._persist_state()
        except Exception:
            pass
        try:
            self._executor.shutdown(wait=False)
        except Exception:
            pass
        self._writer_lock.release()

    def __enter__(self) -> "Collector":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


__all__ = [
    "Collector",
    "EventCallback",
    "SNAPSHOT_SCHEMA_VERSION",
    "Snapshot",
    "WriterLock",
]
