"""Opt-in self-healing watchdog policy engine and verified hop retries."""

from __future__ import annotations

import collections
import ipaddress
import random
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional, Sequence, Tuple

from .collector import Snapshot
from .probes import EgressFetcherFn, RunnerFn, check_guard_state, probe_egress_ip, warp_cmd
from .util import run_cmd

EXACT_LINUX_RESTART_CMDS: Dict[str, Tuple[str, ...]] = {
    "guard": ("systemctl", "--user", "restart", "opencode-unlimited-guard.service"),
    "keeper": ("sudo", "-n", "systemctl", "restart", "opencode-unlimited-keeper.service"),
}

MONITORED_SERVICES_BY_PLATFORM: Dict[str, Tuple[str, ...]] = {
    "linux": ("guard", "keeper"),
    "macos": ("launchd",),
    "windows": ("openhop", "warp-svc"),
}

# All service keys monitored across supported platforms.
ALL_MONITORED_SERVICE_KEYS = frozenset(
    k for keys in MONITORED_SERVICES_BY_PLATFORM.values() for k in keys
)


@dataclass
class HealConfig:
    enabled: bool = True
    cooldown_seconds: float = 120.0
    max_attempts_per_hour: int = 3
    proxy_down_samples: int = 3
    service_down_samples: int = 3
    flap_threshold: int = 4
    flap_window_seconds: float = 300.0
    hop_max_retries: int = 5
    hop_backoff_base: float = 1.0
    hop_backoff_cap: float = 10.0
    skip_while_paused: bool = True
    circuit_breaker_failures: int = 3
    circuit_breaker_reset_seconds: float = 600.0

    @classmethod
    def from_mapping(cls, data: Optional[Mapping[str, Any]]) -> "HealConfig":
        if not data:
            return cls()
        return cls(
            enabled=bool(data.get("enabled", True)),
            cooldown_seconds=float(data.get("cooldown_seconds", 120)),
            max_attempts_per_hour=int(data.get("max_attempts_per_hour", 3)),
            proxy_down_samples=int(data.get("proxy_down_samples", 3)),
            service_down_samples=int(data.get("service_down_samples", 3)),
            flap_threshold=int(data.get("flap_threshold", 4)),
            flap_window_seconds=float(data.get("flap_window_seconds", 300)),
            hop_max_retries=int(data.get("hop_max_retries", 5)),
            hop_backoff_base=float(data.get("hop_backoff_base", 1.0)),
            hop_backoff_cap=float(data.get("hop_backoff_cap", 10.0)),
            skip_while_paused=bool(data.get("skip_while_paused", True)),
            circuit_breaker_failures=int(data.get("circuit_breaker_failures", 3)),
            circuit_breaker_reset_seconds=float(data.get("circuit_breaker_reset_seconds", 600)),
        )


@dataclass
class HealDecision:
    rule: str  # "proxy_down", "service_guard", "service_keeper", "warp_flap"
    action: str  # "fix_proxy", "restart_guard", "restart_keeper", "reconnect_warp"
    reason: str
    suppressed: bool = False
    suppression_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule": self.rule,
            "action": self.action,
            "reason": self.reason,
            "suppressed": self.suppressed,
            "suppression_reason": self.suppression_reason,
        }


@dataclass
class _RuleState:
    last_attempt_at: Optional[float] = None
    attempt_timestamps: Deque[float] = field(default_factory=collections.deque)
    consecutive_failures: int = 0
    circuit_open_until: Optional[float] = None


class HealPolicy:
    """Pure, deterministic self-healing policy engine (no I/O)."""

    def __init__(
        self,
        config: Optional[HealConfig] = None,
        clock: Callable[[], float] = time.monotonic,
        jitter_fn: Optional[Callable[[float], float]] = None,
    ) -> None:
        self.config = config or HealConfig()
        self._clock = clock
        self._jitter = jitter_fn or (lambda base: random.uniform(0.0, min(5.0, base * 0.1)))

        self._proxy_down_streak = 0
        self._drift_streak = 0
        self._service_down_streaks: Dict[str, int] = {}
        self._last_warp_status: Optional[str] = None
        self._flap_events: Deque[float] = collections.deque()
        self._rules: Dict[str, _RuleState] = {}

    def _rule_state(self, rule: str) -> _RuleState:
        st = self._rules.get(rule)
        if st is None:
            st = _RuleState()
            self._rules[rule] = st
        return st

    def _prune_attempts(self, st: _RuleState, now: float) -> None:
        cutoff = now - 3600.0
        while st.attempt_timestamps and st.attempt_timestamps[0] < cutoff:
            st.attempt_timestamps.popleft()

    def _check_suppression(self, rule: str, now: float) -> Optional[str]:
        st = self._rule_state(rule)
        self._prune_attempts(st, now)
        if st.circuit_open_until is not None:
            if now < st.circuit_open_until:
                return f"circuit_open ({int(st.circuit_open_until - now)}s remaining)"
            st.circuit_open_until = None
            st.consecutive_failures = 0
        if len(st.attempt_timestamps) >= self.config.max_attempts_per_hour:
            return f"max_attempts_per_hour ({self.config.max_attempts_per_hour}) reached"
        if st.last_attempt_at is not None:
            backoff = min(
                self.config.cooldown_seconds * (2 ** max(0, st.consecutive_failures)),
                max(self.config.cooldown_seconds, 900.0),
            )
            elapsed = now - st.last_attempt_at
            if elapsed < backoff:
                return f"cooldown ({int(backoff - elapsed)}s remaining)"
        return None

    def record_outcome(self, rule: str, ok: bool, now: Optional[float] = None) -> None:
        ts = self._clock() if now is None else now
        st = self._rule_state(rule)
        self._prune_attempts(st, ts)
        st.last_attempt_at = ts
        st.attempt_timestamps.append(ts)
        if ok:
            st.consecutive_failures = 0
            st.circuit_open_until = None
        else:
            st.consecutive_failures += 1
            if st.consecutive_failures >= self.config.circuit_breaker_failures:
                st.circuit_open_until = ts + self.config.circuit_breaker_reset_seconds

    def reset_circuit(self, rule: Optional[str] = None) -> None:
        if rule is None:
            for st in self._rules.values():
                st.consecutive_failures = 0
                st.circuit_open_until = None
        elif rule in self._rules:
            self._rules[rule].consecutive_failures = 0
            self._rules[rule].circuit_open_until = None

    def evaluate(
        self,
        snapshot: Snapshot,
        *,
        paused: bool = False,
        manual_busy: bool = False,
        now: Optional[float] = None,
    ) -> List[HealDecision]:
        ts = self._clock() if now is None else now
        decisions: List[HealDecision] = []

        # Track flapping window whenever status flips between connected/disconnected.
        cur_warp = snapshot.warp_status
        if (
            self._last_warp_status is not None
            and self._last_warp_status != cur_warp
            and {self._last_warp_status, cur_warp} <= {"connected", "disconnected", "connecting"}
            and cur_warp in ("connected", "disconnected")
        ):
            self._flap_events.append(ts)
        self._last_warp_status = cur_warp
        flap_cutoff = ts - self.config.flap_window_seconds
        while self._flap_events and self._flap_events[0] < flap_cutoff:
            self._flap_events.popleft()

        # Track proxy-down streak.
        if snapshot.mode == "unlimited" and snapshot.proxy_open is False:
            self._proxy_down_streak += 1
        else:
            self._proxy_down_streak = 0

        # Track MASQUE / proxy-mode drift while connected in unlimited mode.
        drifted = (
            snapshot.mode == "unlimited"
            and snapshot.warp_status == "connected"
            and (
                (bool(snapshot.warp_mode) and snapshot.warp_mode.lower() != "proxy")
                or (bool(snapshot.warp_protocol) and snapshot.warp_protocol.lower() != "masque")
            )
        )
        if drifted:
            self._drift_streak += 1
        else:
            self._drift_streak = 0

        # Track service-down streaks across Linux, macOS, and Windows.
        monitored = MONITORED_SERVICES_BY_PLATFORM.get(snapshot.platform or "linux", ("guard", "keeper"))
        for svc in snapshot.services:
            if svc.key in monitored and svc.state in ("inactive", "failed"):
                self._service_down_streaks[svc.key] = self._service_down_streaks.get(svc.key, 0) + 1
            elif svc.key in monitored:
                self._service_down_streaks[svc.key] = 0

        # Global safety gates (never act in account/no-warp/uninstalled mode or when disabled).
        global_suppression: Optional[str] = None
        if not self.config.enabled:
            global_suppression = "disabled"
        elif snapshot.mode != "unlimited":
            global_suppression = f"mode={snapshot.mode}"
        elif paused and self.config.skip_while_paused:
            global_suppression = "paused"
        elif manual_busy:
            global_suppression = "manual_action_in_progress"

        def _maybe_add(rule: str, action: str, reason: str) -> None:
            if global_suppression is not None:
                decisions.append(HealDecision(rule, action, reason, suppressed=True, suppression_reason=global_suppression))
                return
            supp = self._check_suppression(rule, ts)
            if supp is not None:
                decisions.append(HealDecision(rule, action, reason, suppressed=True, suppression_reason=supp))
            else:
                decisions.append(HealDecision(rule, action, reason))

        if self._proxy_down_streak >= self.config.proxy_down_samples:
            _maybe_add(
                "proxy_down",
                "fix_proxy",
                f"proxy :{snapshot.proxy_port} closed for {self._proxy_down_streak} consecutive samples",
            )
        elif self._drift_streak >= self.config.proxy_down_samples:
            _maybe_add(
                "masque_drift",
                "fix_proxy",
                f"WARP drifted to mode={snapshot.warp_mode or '?'} proto={snapshot.warp_protocol or '?'} for {self._drift_streak} consecutive samples",
            )

        for key in monitored:
            streak = self._service_down_streaks.get(key, 0)
            if streak >= self.config.service_down_samples:
                _maybe_add(
                    f"service_{key}",
                    f"restart_{key}",
                    f"{key} inactive/failed for {streak} consecutive samples",
                )

        if len(self._flap_events) >= self.config.flap_threshold:
            _maybe_add(
                "warp_flap",
                "reconnect_warp",
                f"WARP transitioned {len(self._flap_events)} times in {int(self.config.flap_window_seconds)}s",
            )

        return decisions


def is_ip_burnt(ip_str: str, burnt_entries: Sequence[str]) -> bool:
    """Return True if ip_str matches any exact burnt IP or CIDR prefix (e.g. /64)."""
    if not ip_str or not burnt_entries:
        return False
    try:
        target = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return ip_str.strip() in {b.strip() for b in burnt_entries}
    for entry in burnt_entries:
        raw = entry.strip()
        if not raw:
            continue
        if "/" in raw:
            try:
                net = ipaddress.ip_network(raw, strict=False)
                if target in net:
                    return True
            except ValueError:
                continue
        else:
            try:
                if target == ipaddress.ip_address(raw):
                    return True
            except ValueError:
                if raw == ip_str.strip():
                    return True
    return False


@dataclass
class VerifiedHopResult:
    ok: bool
    attempts: int
    duration_s: float
    pre_ip: str = ""
    post_ip: str = ""
    burnt: bool = False
    error: str = ""
    colo: str = ""
    opencode_ok: bool = False
    resumed_sessions: int = 0
    recycled_burnt: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "attempts": self.attempts,
            "duration_s": round(self.duration_s, 3),
            "pre_ip": self.pre_ip,
            "post_ip": self.post_ip,
            "burnt": self.burnt,
            "error": self.error,
            "colo": self.colo,
            "opencode_ok": self.opencode_ok,
            "resumed_sessions": self.resumed_sessions,
            "recycled_burnt": self.recycled_burnt,
        }


def run_verified_hop(
    *,
    platform: str,
    hop_bin: Path,
    proxy_host: str = "127.0.0.1",
    proxy_port: int = 40000,
    guard_state_file: Optional[Path] = None,
    max_retries: int = 3,
    backoff_base: float = 2.0,
    backoff_cap: float = 30.0,
    runner: RunnerFn = run_cmd,
    egress_fetcher: Optional[EgressFetcherFn] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    burnt_override: Optional[Sequence[str]] = None,
    on_verified_success: Optional[Callable[[VerifiedHopResult], None]] = None,
    warp_cli: Optional[Path] = None,
    paths: Optional[Any] = None,
    native: bool = False,
    verify_opencode: bool = True,
    auto_resume: bool = False,
) -> VerifiedHopResult:
    """Execute hop with post-hop egress verification and burnt IP/prefix rejection.

    When ``native=True`` and ``warp_cli`` + ``paths`` are supplied, delegates to
    ``sethop.router.run_native_hop``. Only calls ``on_verified_success`` when the
    post-hop IP is present, changed from the pre-hop IP, and not burnt.
    """
    if native and warp_cli is not None and paths is not None:
        from .router import run_native_hop

        return run_native_hop(
            paths=paths,
            warp_cli=warp_cli,
            hop_bin=hop_bin,
            proxy_host=proxy_host,
            proxy_port=proxy_port,
            max_retries=max_retries,
            backoff_base=backoff_base,
            backoff_cap=backoff_cap,
            verify_opencode=verify_opencode,
            auto_resume=auto_resume,
            runner=runner,
            egress_fetcher=egress_fetcher,
            sleep_fn=sleep_fn,
            clock=clock,
            on_verified_success=on_verified_success,
        )
    t0 = clock()
    pre = probe_egress_ip(proxy_host, proxy_port, via_proxy=True, fetcher=egress_fetcher)
    pre_ip = pre.ip
    if burnt_override is not None:
        burnt_entries: Tuple[str, ...] = tuple(burnt_override)
    else:
        burnt_entries = check_guard_state(platform, guard_state_file).burnt_entries

    argv = [str(hop_bin), "--hop"] if platform == "windows" else [str(hop_bin)]
    attempts = 0
    last_post_ip = ""
    last_burnt = False
    last_error = ""
    max_attempts = max(1, int(max_retries))

    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        try:
            rc, out, err, run_err = runner(argv, timeout=60.0)
        except TypeError:
            rc, out, err, run_err = runner(argv)

        if run_err or rc != 0:
            last_error = run_err or (err.strip() or out.strip() or f"exit {rc}").splitlines()[0]
        else:
            post = probe_egress_ip(proxy_host, proxy_port, via_proxy=True, fetcher=egress_fetcher)
            last_post_ip = post.ip
            if not last_post_ip:
                last_burnt = False
                last_error = "post-hop egress IP unavailable"
            elif pre_ip and last_post_ip == pre_ip:
                last_burnt = False
                last_error = f"egress IP unchanged ({last_post_ip})"
            elif is_ip_burnt(last_post_ip, burnt_entries):
                last_burnt = True
                last_error = f"post-hop IP {last_post_ip} is in burnt set"
            else:
                result = VerifiedHopResult(
                    ok=True,
                    attempts=attempts,
                    duration_s=clock() - t0,
                    pre_ip=pre_ip,
                    post_ip=last_post_ip,
                    burnt=False,
                    error="",
                )
                if on_verified_success is not None:
                    on_verified_success(result)
                return result

        if attempt < max_attempts:
            delay = min(backoff_base * (2 ** (attempt - 1)), backoff_cap)
            sleep_fn(delay)

    return VerifiedHopResult(
        ok=False,
        attempts=attempts,
        duration_s=clock() - t0,
        pre_ip=pre_ip,
        post_ip=last_post_ip,
        burnt=last_burnt,
        error=last_error or "hop verification failed",
    )


class HealEngine:
    """Executes policy-approved self-heal actions using exact allow-listed commands."""

    def __init__(
        self,
        policy: HealPolicy,
        *,
        platform: str = "linux",
        warp_cli: Optional[Path] = None,
        openhop_exe: Optional[Path] = None,
        launchd_plist: Optional[Path] = None,
        proxy_port: int = 40000,
        runner: RunnerFn = run_cmd,
        audit_fn: Optional[Callable[[str, str, str], None]] = None,
        notify_fn: Optional[Callable[[str, str, str], None]] = None,
        action_lock: Optional[threading.Lock] = None,
    ) -> None:
        self.policy = policy
        self.platform = platform
        self.warp_cli = warp_cli
        self.openhop_exe = openhop_exe
        self.launchd_plist = launchd_plist
        self.proxy_port = proxy_port
        self.runner = runner
        self._audit = audit_fn
        self._notify = notify_fn
        self._action_lock = action_lock or threading.Lock()

    def _audit_event(self, action: str, result: str, detail: str) -> None:
        if self._audit is not None:
            self._audit(action, result, detail)

    def _notify_event(self, event: str, title: str, message: str) -> None:
        if self._notify is not None:
            self._notify(event, title, message)

    def execute_decision(self, decision: HealDecision) -> Tuple[bool, str]:
        if decision.suppressed:
            self._audit_event(decision.action, "suppressed", decision.suppression_reason)
            return False, decision.suppression_reason

        if not self._action_lock.acquire(blocking=False):
            self._audit_event(decision.action, "suppressed", "action_lock_busy")
            return False, "action_lock_busy"

        try:
            if decision.action == "fix_proxy":
                ok, detail = self._run_fix_proxy()
            elif decision.action.startswith("restart_"):
                unit_key = decision.action[len("restart_") :]
                ok, detail = self._run_restart(unit_key)
            elif decision.action == "reconnect_warp":
                ok, detail = self._run_reconnect()
            else:
                ok, detail = False, f"unknown action: {decision.action}"
        finally:
            self._action_lock.release()

        self.policy.record_outcome(decision.rule, ok)
        result_label = "ok" if ok else "failed"
        self._audit_event(decision.action, result_label, detail)
        if ok:
            self._notify_event("heal_recovered", f"sethop recovered ({decision.action})", detail)
        else:
            self._notify_event("heal_failed", f"sethop heal failed ({decision.action})", detail)
        return ok, detail

    def _run_fix_proxy(self) -> Tuple[bool, str]:
        if not self.warp_cli:
            return False, "warp-cli not found"
        if self.platform == "linux":
            try:
                self.runner(["systemctl", "--user", "stop", "warp-taskbar.service"], timeout=5.0)
            except TypeError:
                self.runner(["systemctl", "--user", "stop", "warp-taskbar.service"])
            except Exception:
                pass
        for args in (
            ("tunnel", "protocol", "set", "MASQUE"),
            ("mode", "proxy"),
            ("proxy", "port", str(self.proxy_port)),
            ("connect",),
        ):
            rc, out, err, run_err = warp_cmd(self.warp_cli, args, timeout=10.0, runner=self.runner)
            if run_err or rc != 0:
                detail = run_err or (err.strip() or out.strip() or f"exit {rc}").splitlines()[0]
                return False, f"{' '.join(args)} failed: {detail}"
        return True, f"MASQUE proxy :{self.proxy_port} restored"

    def _run_reconnect(self) -> Tuple[bool, str]:
        if not self.warp_cli:
            return False, "warp-cli not found"
        warp_cmd(self.warp_cli, ("disconnect",), timeout=10.0, runner=self.runner)
        rc, out, err, run_err = warp_cmd(self.warp_cli, ("connect",), timeout=15.0, runner=self.runner)
        if run_err or rc != 0:
            detail = run_err or (err.strip() or out.strip() or f"exit {rc}").splitlines()[0]
            return False, f"reconnect failed: {detail}"
        return True, "WARP reconnected"

    def _run_restart(self, unit_key: str) -> Tuple[bool, str]:
        if self.platform == "linux" and unit_key in EXACT_LINUX_RESTART_CMDS:
            argv: List[str] = list(EXACT_LINUX_RESTART_CMDS[unit_key])
        elif self.platform == "macos" and unit_key == "launchd":
            import os as _os

            uid = _os.getuid() if hasattr(_os, "getuid") else 0
            argv = ["launchctl", "kickstart", "-k", f"gui/{uid}/opencode-unlimited"]
        elif self.platform == "windows" and unit_key == "warp-svc":
            argv = ["sc", "start", "warp-svc"]
        elif self.platform == "windows" and unit_key == "openhop":
            if not self.openhop_exe or not self.openhop_exe.exists():
                return False, "openhop.exe not found"
            import subprocess

            try:
                subprocess.Popen(
                    [str(self.openhop_exe), "--tray"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True, "openhop.exe relaunched"
            except OSError as exc:
                return False, f"openhop.exe relaunch failed: {exc}"
        else:
            return False, f"unsupported service restart {unit_key!r} on {self.platform}"
        try:
            rc, out, err, run_err = self.runner(argv, timeout=15.0)
        except TypeError:
            rc, out, err, run_err = self.runner(argv)
        if run_err or rc != 0:
            detail = run_err or (err.strip() or out.strip() or f"exit {rc}").splitlines()[0]
            return False, f"restart {unit_key} failed: {detail}"
        return True, f"{unit_key} restarted"


__all__ = [
    "ALL_MONITORED_SERVICE_KEYS",
    "EXACT_LINUX_RESTART_CMDS",
    "MONITORED_SERVICES_BY_PLATFORM",
    "HealConfig",
    "HealDecision",
    "HealEngine",
    "HealPolicy",
    "VerifiedHopResult",
    "is_ip_burnt",
    "run_verified_hop",
]
