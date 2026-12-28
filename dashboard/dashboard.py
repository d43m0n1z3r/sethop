#!/usr/bin/env python3
"""
sethop CLI Dashboard (sethop-dash)
Real-time terminal control panel for openhop across Linux, macOS, and Windows.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Deque, Dict, List, Optional, Tuple

try:
    from blessed import Terminal  # type: ignore
except ImportError:
    Terminal = None  # type: ignore

try:
    from wcwidth import wcwidth as _wcwidth  # type: ignore
except ImportError:
    _wcwidth = None  # type: ignore


# ---------------------------------------------------------------------------
# ANSI styling & width-safe text helpers
# ---------------------------------------------------------------------------

ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
ANSI_TOKEN_RE = re.compile(r"(\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]))")

# Calm graphite + slate palette (256-color, comfortable for long sessions)
PALETTE = {
    "fg": "\033[38;5;252m",
    "fg_bright": "\033[38;5;255m",
    "fg_sec": "\033[38;5;246m",
    "fg_muted": "\033[38;5;241m",
    "border": "\033[38;5;239m",
    "border_focus": "\033[38;5;74m",
    "accent": "\033[38;5;74m",
    "accent_sel": "\033[48;5;24;38;5;255m",
    "ok": "\033[38;5;78m",
    "warn": "\033[38;5;215m",
    "err": "\033[38;5;203m",
    "bold": "\033[1m",
    "reset": "\033[0m",
}

USE_COLOR = True


def set_color_enabled(enabled: bool) -> None:
    global USE_COLOR
    USE_COLOR = enabled


def style(text: str, *names: str) -> str:
    if not USE_COLOR or not text:
        return text
    prefix = "".join(PALETTE.get(name, "") for name in names)
    if not prefix:
        return text
    return f"{prefix}{text}{PALETTE['reset']}"


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def char_width(ch: str) -> int:
    if ch == "\t":
        return 4
    if _wcwidth is not None:
        w = _wcwidth(ch)
        return w if w >= 0 else 0
    if ord(ch) < 32 or ord(ch) == 127:
        return 0
    return 1


def visible_len(text: str) -> int:
    plain = strip_ansi(text)
    return sum(char_width(ch) for ch in plain)


def truncate_ansi(text: str, max_width: int, ellipsis: str = "…") -> str:
    """Truncate text to at most max_width terminal cells without breaking ANSI escapes."""
    if max_width <= 0:
        return ""
    if visible_len(text) <= max_width:
        return text

    ell_w = visible_len(ellipsis)
    target_w = max(0, max_width - ell_w) if max_width > ell_w else max_width
    append_ell = max_width > ell_w

    out: List[str] = []
    width = 0
    saw_ansi = False
    done = False

    for token in ANSI_TOKEN_RE.split(text):
        if not token:
            continue
        if ANSI_RE.fullmatch(token):
            if not done:
                out.append(token)
                saw_ansi = True
            continue
        for ch in token:
            cw = char_width(ch)
            if width + cw > target_w:
                done = True
                break
            out.append(ch)
            width += cw
        if done:
            break

    if append_ell:
        out.append(ellipsis)
    if saw_ansi and USE_COLOR:
        out.append(PALETTE["reset"])
    return "".join(out)


def pad_ansi(text: str, width: int, align: str = "left") -> str:
    """Truncate or pad text to exact visible width (ANSI-aware)."""
    if width <= 0:
        return ""
    if visible_len(text) > width:
        text = truncate_ansi(text, width)
    gap = max(0, width - visible_len(text))
    if align == "right":
        return (" " * gap) + text
    if align == "center":
        left = gap // 2
        return (" " * left) + text + (" " * (gap - left))
    return text + (" " * gap)


def wrap_plain(text: str, width: int) -> List[str]:
    """Word-wrap plain text lines (preserving empty lines) to terminal width."""
    if width <= 4:
        return [text]
    result: List[str] = []
    for raw in text.splitlines() or [""]:
        line = raw.expandtabs(4)
        if not line:
            result.append("")
            continue
        while visible_len(line) > width:
            # Split cleanly near max width
            acc = 0
            last_space = -1
            cut = 0
            for idx, ch in enumerate(line):
                cw = char_width(ch)
                if acc + cw > width:
                    break
                if ch == " ":
                    last_space = idx
                acc += cw
                cut = idx + 1
            if last_space > width // 3:
                result.append(line[:last_space])
                line = line[last_space + 1 :]
            else:
                if cut == 0:
                    cut = 1
                result.append(line[:cut])
                line = line[cut:]
        result.append(line)
    return result


def make_box(
    title: str,
    body_lines: List[str],
    width: int,
    right_meta: str = "",
    focused: bool = False,
    height: Optional[int] = None,
) -> List[str]:
    """Render a rounded Unicode panel guaranteed to be exact `width` cells wide."""
    width = max(12, width)
    inner = width - 4  # "│ " + inner + " │"
    bcolor = "border_focus" if focused else "border"

    # Top border: ╭─ Title ────── meta ─╮
    title_str = truncate_ansi(title, max(4, inner - 2))
    title_seg = f" {style(title_str, 'fg_bright', 'bold')} "
    title_w = visible_len(title_seg)

    meta_seg = ""
    meta_w = 0
    if right_meta:
        max_meta = width - 4 - title_w - 2
        if max_meta >= 3:
            clipped_meta = truncate_ansi(right_meta, max_meta)
            meta_seg = f" {clipped_meta} "
            meta_w = visible_len(meta_seg)

    dash_total = max(0, width - 2 - 1 - title_w - meta_w)
    top = (
        style("╭─", bcolor)
        + title_seg
        + style("─" * dash_total, bcolor)
        + meta_seg
        + style("╮", bcolor)
    )
    # Edge safety: if right_meta took space without trailing dash, adjust
    if visible_len(top) < width:
        top = (
            style("╭─", bcolor)
            + title_seg
            + style("─" * (dash_total + (width - visible_len(top))), bcolor)
            + meta_seg
            + style("╮", bcolor)
        )

    lines = list(body_lines)
    if height is not None:
        target_inner = max(0, height - 2)
        if len(lines) < target_inner:
            lines.extend([""] * (target_inner - len(lines)))
        elif len(lines) > target_inner:
            lines = lines[:target_inner]

    out = [top]
    for line in lines:
        out.append(style("│", bcolor) + " " + pad_ansi(line, inner) + " " + style("│", bcolor))
    out.append(style("╰" + ("─" * (width - 2)) + "╯", bcolor))
    return out


def join_columns(
    left: List[str],
    right: List[str],
    left_w: int,
    right_w: int,
    gap: int = 2,
) -> List[str]:
    rows = max(len(left), len(right))
    spacer = " " * gap
    out: List[str] = []
    for i in range(rows):
        l_line = left[i] if i < len(left) else " " * left_w
        r_line = right[i] if i < len(right) else " " * right_w
        out.append(l_line + spacer + r_line)
    return out


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h >= 24:
        d, h = divmod(h, 24)
        return f"{d}d {h:02d}h {m:02d}m"
    return f"{h:02d}:{m:02d}:{s:02d}"


def short_path(path: Optional[Path]) -> str:
    if path is None:
        return "not found"
    try:
        home = str(Path.home())
        s = str(path)
        if s.startswith(home):
            return "~" + s[len(home) :]
        return s
    except Exception:
        return str(path)


def run_cmd(
    argv: List[str],
    timeout: float = 5.0,
) -> Tuple[Optional[int], str, str, Optional[str]]:
    """Run subprocess safely without stdin hijack or hangs.

    Returns (returncode, stdout, stderr, error_message).
    """
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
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


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class ActivityEntry:
    timestamp: str
    level: str  # "info", "ok", "warn", "error"
    message: str


@dataclass
class CommandResult:
    title: str
    command: str
    returncode: Optional[int]
    output: str
    duration_s: float
    timestamp: str


@dataclass
class ServiceInfo:
    key: str
    label: str
    state: str  # active, inactive, failed, activating, not_found, unavailable, unknown
    note: str = ""


@dataclass
class QuickAction:
    key: str
    label: str
    handler_name: str
    confirm: Optional[str] = None


@dataclass
class HitBox:
    row: int       # 1-indexed terminal row
    col_start: int # 1-indexed inclusive
    col_end: int   # 1-indexed inclusive
    action: str    # e.g. "action:0", "tab:activity", "back", "pause", "confirm:yes", ...


@dataclass
class MouseEvent:
    button: int
    col: int
    row: int
    pressed: bool


SGR_MOUSE_RE = re.compile(r"^<(\d+);(\d+);(\d+)([Mm])$")


QUICK_ACTIONS: List[QuickAction] = [
    QuickAction("h", "Hop", "action_hop"),
    QuickAction("d", "Doctor", "action_doctor"),
    QuickAction("t", "Toggle", "action_toggle"),
    QuickAction("c", "Connect", "action_connect"),
    QuickAction("s", "Disconnect", "action_disconnect"),
    QuickAction("f", "Fix proxy", "action_fix_proxy"),
    QuickAction("1", "Start svc", "action_start_services"),
    QuickAction("0", "Stop svc", "action_stop_services"),
    QuickAction("r", "Refresh", "action_refresh"),
    QuickAction("l", "Logs", "action_open_logs"),
    QuickAction("?", "Help", "action_open_help"),
]

SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


# ---------------------------------------------------------------------------
# Dashboard controller & renderer
# ---------------------------------------------------------------------------


class Dashboard:
    PROXY_HOST = "127.0.0.1"
    PROXY_PORT = 40000
    EGRESS_TTL = 30.0
    QUOTA_PATTERNS = (
        re.compile(r"free usage limit", re.IGNORECASE),
        re.compile(r"quota\s*(exceeded|limit|hit|reached)", re.IGNORECASE),
        re.compile(r"\bquota\b", re.IGNORECASE),
    )
    TIMESTAMP_RE = re.compile(
        r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}|\d{2}:\d{2}:\d{2})\b"
    )
    IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
    IPV6_RE = re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,}[0-9a-fA-F:]{0,6}\b")

    def __init__(self, refresh_interval: float = 2.0) -> None:
        self.term = Terminal() if Terminal is not None else None
        self.platform = self.detect_platform()
        self.script_dir = Path(__file__).resolve().parent
        self.lock = threading.RLock()

        # State
        self.running = True
        self.paused = False
        self.refresh_interval = max(1.0, min(30.0, float(refresh_interval)))
        self.last_refresh_at = 0.0
        self.last_refresh_duration_ms = 0
        self.refreshing = False
        self.spin_idx = 0

        # Mode & WARP
        self.mode = "unknown"
        self.mode_detail = ""
        self.warp_status = "unknown"
        self.warp_detail = ""
        self.warp_mode = ""
        self.warp_protocol = ""
        self.egress_ip = ""
        self.egress_meta = ""
        self.egress_latency_ms: Optional[int] = None
        self.last_egress_check = 0.0
        self.connected_since: Optional[float] = None
        self.proxy_open: Optional[bool] = None

        # Services
        self.services: List[ServiceInfo] = []

        # Telemetry & Quota
        self.rotation_count = 0
        self.guard_hops: Optional[int] = None
        self.guard_burnt_count = 0
        self.last_hop_ts: Optional[str] = None
        self.quota_hit_count = 0
        self.last_quota_hit: Optional[str] = None
        self.last_quota_ts: Optional[str] = None
        self.last_seen_quota_line: Optional[str] = None
        self.opencode_log_file: Optional[Path] = None
        self.log_tail_lines: List[str] = []
        self.guard_state_file = Path.home() / ".local" / "share" / "opencode-unlimited" / "guard" / "state.json"

        # Paths (resolved dynamically)
        self.warp_cli: Optional[Path] = None
        self.hop_bin: Optional[Path] = None
        self.doctor_bin: Optional[Path] = None
        self.toggle_script: Optional[Path] = None
        self.openhop_shim: Optional[Path] = None
        self.openhop_exe: Optional[Path] = None
        self.opencode_log_dir: Optional[Path] = None
        self.launchd_plist = Path.home() / "Library" / "LaunchAgents" / "opencode-unlimited.plist"
        self.state_file = self._get_state_file()

        # Activity & command feedback
        self.activity: Deque[ActivityEntry] = collections.deque(maxlen=200)
        self.last_command: Optional[CommandResult] = None
        self.busy_action: Optional[str] = None
        self.status_message = ""
        self.status_level = "info"
        self.status_until = 0.0

        # UI navigation & views
        # Views: "main", "output", "logs", "help"
        self.view = "main"
        self.selected_action = 0
        self.scroll_offset = 0
        self.activity_scroll = 0
        self.logs_tab = "activity"  # "activity" or "opencode"
        self.pending_confirm: Optional[Tuple[str, Callable[[], None]]] = None
        self.hit_boxes: List[HitBox] = []
        self._last_size: Tuple[int, int] = (0, 0)
        self._last_view = ""
        self._needs_full_clear = True

        # Load paths & persisted counters
        self.resolve_paths()
        self._load_state()
        self.add_activity("info", f"Dashboard ready ({self.platform})")

    @staticmethod
    def detect_platform() -> str:
        if sys.platform == "win32":
            return "windows"
        if sys.platform == "darwin":
            return "macos"
        return "linux"

    def _get_state_file(self) -> Path:
        if self.platform == "windows":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "sethop"
            return base / "dashboard-state.json"
        xdg = os.environ.get("XDG_STATE_HOME")
        base = Path(xdg) / "sethop-dash" if xdg else Path.home() / ".local" / "state" / "sethop-dash"
        return base / "state.json"

    def _load_state(self) -> None:
        try:
            if not self.state_file.exists():
                return
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.rotation_count = max(0, int(data.get("rotation_count", 0)))
                last_hop = data.get("last_hop_ts")
                if isinstance(last_hop, str) and last_hop:
                    self.last_hop_ts = last_hop
        except (OSError, ValueError, TypeError):
            pass

    def _save_state(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "rotation_count": self.rotation_count,
                "last_hop_ts": self.last_hop_ts,
            }
            self.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _find_binary(self, name: str, fallbacks: List[Path]) -> Optional[Path]:
        found = shutil.which(name)
        if found:
            return Path(found)
        for cand in fallbacks:
            if cand.exists():
                return cand
        return None

    def resolve_paths(self) -> None:
        home = Path.home()
        if self.platform == "windows":
            local = Path(os.environ.get("LOCALAPPDATA", ""))
            prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            exe_candidates = [
                local / "sethop" / "openhop.exe",
                local / "openhop-setup" / "openhop.exe",
            ]
            self.openhop_exe = next((p for p in exe_candidates if p.exists()), exe_candidates[0])
            self.warp_cli = self._find_binary(
                "warp-cli.exe",
                [
                    local / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe",
                    prog / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe",
                ],
            )
            self.opencode_log_dir = local / "openhop" / "logs"
            self.hop_bin = self.openhop_exe if self.openhop_exe.exists() else None
            self.doctor_bin = self.openhop_exe if self.openhop_exe.exists() else None
            toggle_candidates = [
                self.script_dir.parent / "installers" / "toggle.ps1",
                self.script_dir / "toggle.ps1",
                Path.cwd() / "installers" / "toggle.ps1",
                Path.cwd() / "toggle.ps1",
                local / "sethop" / "toggle.ps1",
                local / "openhop-setup" / "toggle.ps1",
            ]
        else:
            self.openhop_shim = home / ".local" / "bin" / "opencode"
            self.warp_cli = self._find_binary(
                "warp-cli",
                [
                    Path("/usr/bin/warp-cli"),
                    Path("/usr/local/bin/warp-cli"),
                    Path("/opt/homebrew/bin/warp-cli"),
                ],
            )
            self.hop_bin = self._find_binary(
                "opencode-unlimited-hop",
                [home / ".local" / "bin" / "opencode-unlimited-hop"],
            )
            self.doctor_bin = self._find_binary(
                "opencode-unlimited-doctor",
                [home / ".local" / "bin" / "opencode-unlimited-doctor"],
            )
            self.opencode_log_dir = home / ".local" / "share" / "opencode" / "log"
            toggle_candidates = [
                self.script_dir.parent / "installers" / "toggle.sh",
                self.script_dir / "toggle.sh",
                Path.cwd() / "installers" / "toggle.sh",
                Path.cwd() / "toggle.sh",
                home / ".local" / "share" / "sethop" / "toggle.sh",
                home / ".local" / "share" / "sethop" / "installers" / "toggle.sh",
                home / ".local" / "share" / "openhop-setup" / "installers" / "toggle.sh",
                home / ".local" / "share" / "opencode-unlimited" / "toggle.sh",
            ]

        self.toggle_script = next((c for c in toggle_candidates if c.exists()), None)

    def add_activity(self, level: str, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.activity.append(ActivityEntry(ts, level, message))

    def set_status(self, message: str, level: str = "info", duration: float = 5.0) -> None:
        with self.lock:
            self.status_message = message
            self.status_level = level
            self.status_until = time.monotonic() + duration

    # -----------------------------------------------------------------------
    # Probes
    # -----------------------------------------------------------------------

    def check_mode(self) -> Tuple[str, str]:
        if self.platform == "windows":
            exe = self.openhop_exe
            rc, out, _, err = run_cmd(
                ["tasklist", "/FI", "IMAGENAME eq openhop.exe", "/NH"],
                timeout=4.0,
            )
            if err:
                return "unknown", err
            if rc == 0 and "openhop.exe" in out.lower():
                return "unlimited", "openhop.exe running"
            if exe and exe.exists():
                return "account", "openhop.exe stopped"
            return "uninstalled", "openhop.exe not found"

        shim = self.openhop_shim
        real_bin = Path.home() / ".opencode" / "bin" / "opencode"
        if shim and shim.exists():
            try:
                if shim.is_symlink():
                    target = os.readlink(shim).lower()
                    if any(k in target for k in ("openhop", "zen-lane", "opencode-unlimited")):
                        return "unlimited", f"shim -> {Path(target).name}"
                data = shim.read_bytes()[:4096]
                if data.startswith(b"#!"):
                    text = data.decode("utf-8", errors="ignore").lower()
                    if any(k in text for k in ("zen-lane", "opencode-unlimited", "openhop")):
                        return "unlimited", "lane shim"
                    return "account", "direct script"
                return "account", "native binary"
            except OSError as exc:
                return "unknown", f"cannot read shim: {exc}"
        if real_bin.exists():
            return "account", "direct opencode binary"
        return "uninstalled", "opencode shim not found"

    def check_proxy_port(self) -> bool:
        try:
            with socket.create_connection((self.PROXY_HOST, self.PROXY_PORT), timeout=0.35):
                return True
        except OSError:
            return False

    def _probe_egress_ip(self, via_proxy: bool) -> Tuple[str, str, Optional[int]]:
        """Fetch egress IP via Cloudflare trace; returns (ip, meta, latency_ms)."""
        start = time.monotonic()
        handlers = []
        if via_proxy:
            proxy_url = f"http://{self.PROXY_HOST}:{self.PROXY_PORT}"
            handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        else:
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(
            "https://1.1.1.1/cdn-cgi/trace",
            headers={"User-Agent": "sethop-dash/1.0"},
        )
        try:
            with opener.open(req, timeout=3.0) as resp:
                raw = resp.read(2048).decode("utf-8", errors="ignore")
            latency = int((time.monotonic() - start) * 1000)
            fields: Dict[str, str] = {}
            for line in raw.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    fields[k.strip()] = v.strip()
            ip = fields.get("ip", "")
            warp = fields.get("warp", "")
            colo = fields.get("colo", "")
            meta_parts = []
            if colo:
                meta_parts.append(colo)
            if warp == "on" or warp == "plus":
                meta_parts.append(f"warp={warp}")
            if via_proxy:
                meta_parts.append(f"via :{self.PROXY_PORT}")
            return ip, " · ".join(meta_parts), latency
        except (urllib.error.URLError, TimeoutError, OSError):
            return "", "", None

    def _warp_cmd(
        self,
        *args: str,
        timeout: float = 4.0,
    ) -> Tuple[Optional[int], str, str, Optional[str]]:
        """Run warp-cli with --accept-tos, falling back cleanly if unsupported."""
        if not self.warp_cli:
            return None, "", "", "warp-cli not found"
        rc, out, err_out, run_err = run_cmd([str(self.warp_cli), "--accept-tos", *args], timeout=timeout)
        if rc not in (0, None) and any(tok in (err_out or "").lower() for tok in ("unexpected argument", "unrecognized")):
            return run_cmd([str(self.warp_cli), *args], timeout=timeout)
        return rc, out, err_out, run_err

    def check_warp_status(self, force_egress: bool = False) -> None:
        if not self.warp_cli or not self.warp_cli.exists():
            with self.lock:
                self.warp_status = "not_installed"
                self.warp_detail = "warp-cli not found"
                self.warp_mode = ""
                self.warp_protocol = ""
                self.egress_ip = ""
                self.egress_meta = ""
                self.egress_latency_ms = None
                self.connected_since = None
            return

        rc, out, err_out, run_err = self._warp_cmd("status", timeout=4.0)
        if run_err:
            with self.lock:
                self.warp_status = "error"
                self.warp_detail = run_err
                self.warp_mode = ""
                self.warp_protocol = ""
                self.egress_ip = ""
                self.egress_meta = ""
                self.egress_latency_ms = None
                self.connected_since = None
            return

        combined = f"{out}\n{err_out}".strip()
        lower = combined.lower()
        first_line = next((ln.strip() for ln in combined.splitlines() if ln.strip()), "")

        status = "unknown"
        detail = ""
        parsed_ip = ""

        if (
            "terms of service" in lower
            or "accept the warp" in lower
            or "privacy policy?" in lower
        ):
            status = "tos_required"
            detail = "run warp-cli --accept-tos status"
        elif "unable to connect" in lower or "daemon is not running" in lower or "os error 2" in lower:
            status = "daemon_down"
            detail = "daemon not running"
        elif "registration missing" in lower:
            status = "unregistered"
            detail = "run: warp-cli registration new"
        elif "disconnecting" in lower:
            status = "connecting"
            detail = "disconnecting"
        elif "disconnected" in lower:
            status = "disconnected"
            detail = "ready to connect"
        elif "connecting" in lower:
            status = "connecting"
            detail = "establishing tunnel"
        elif "connected" in lower:
            status = "connected"
            detail = "healthy" if "healthy" in lower else "tunnel active"
            m4 = self.IPV4_RE.search(combined)
            m6 = self.IPV6_RE.search(combined)
            parsed_ip = m4.group(0) if m4 else (m6.group(0) if m6 else "")
        elif rc != 0:
            status = "error"
            detail = first_line or f"exit code {rc}"
        else:
            status = "unknown"
            detail = first_line or "unrecognized status"

        # Query WARP mode & protocol whenever the daemon is reachable
        warp_mode = ""
        warp_protocol = ""
        if status != "daemon_down":
            s_rc, s_out, _, s_err = self._warp_cmd("settings", timeout=4.0)
            if not s_err and s_rc == 0 and s_out:
                m_mode = re.search(r"Mode:\s*(\S+)", s_out, re.IGNORECASE)
                if m_mode:
                    warp_mode = m_mode.group(1).strip().lower()
                m_proto = re.search(r"WARP tunnel protocol:\s*(\S+)", s_out, re.IGNORECASE)
                if m_proto:
                    warp_protocol = m_proto.group(1).strip().lower()

        # When warp-cli is blocked on ToS prompt, verify live WARP tunnel via proxy trace
        now = time.monotonic()
        probed_already = False
        if status == "tos_required" and self.proxy_open:
            ip, meta, latency = self._probe_egress_ip(via_proxy=True)
            if ip and ("warp=on" in meta or "warp=plus" in meta):
                status = "connected"
                detail = meta
                probed_already = True
                with self.lock:
                    self.last_egress_check = now
                    self.egress_ip = ip
                    self.egress_meta = meta
                    self.egress_latency_ms = latency
                    if self.connected_since is None:
                        self.connected_since = now

        prev_status = self.warp_status
        with self.lock:
            self.warp_status = status
            self.warp_detail = detail
            self.warp_mode = warp_mode
            self.warp_protocol = warp_protocol
            if status == "connected":
                if self.connected_since is None:
                    self.connected_since = time.monotonic()
                if parsed_ip and not self.egress_ip:
                    self.egress_ip = parsed_ip
            else:
                self.connected_since = None
                self.egress_ip = ""
                self.egress_meta = ""
                self.egress_latency_ms = None

        if prev_status != "unknown" and prev_status != status:
            level = "ok" if status == "connected" else ("warn" if status in ("connecting", "disconnected", "tos_required") else "error")
            self.add_activity(level, f"WARP state: {prev_status} -> {status}")

        # Probe actual egress IP with TTL cache when connected
        if not probed_already and status == "connected" and (force_egress or (now - self.last_egress_check) >= self.EGRESS_TTL or not self.egress_ip):
            via_proxy = bool(self.proxy_open)
            ip, meta, latency = self._probe_egress_ip(via_proxy=via_proxy)
            if not ip and via_proxy:
                ip, meta, latency = self._probe_egress_ip(via_proxy=False)
            with self.lock:
                self.last_egress_check = now
                if ip:
                    self.egress_ip = ip
                    self.egress_meta = meta
                    self.egress_latency_ms = latency
                elif parsed_ip:
                    self.egress_ip = parsed_ip
                    self.egress_meta = "from warp-cli"
                    self.egress_latency_ms = None

    def _query_systemd_unit(self, label: str, key: str, unit: str, user: bool = False) -> ServiceInfo:
        cmd = ["systemctl"]
        if user:
            cmd.append("--user")
        cmd.extend(["show", unit, "--property=ActiveState,LoadState,SubState"])
        rc, out, err_out, run_err = run_cmd(cmd, timeout=4.0)
        if run_err:
            return ServiceInfo(key, label, "unavailable", run_err)
        err_l = (err_out or "").lower()
        if (
            "not been booted with systemd" in err_l
            or "failed to connect to user scope bus" in err_l
            or "failed to connect to system scope bus" in err_l
            or "failed to connect to bus" in err_l
        ):
            note = "no user bus" if user else "no systemd bus"
            return ServiceInfo(key, label, "unavailable", note)
        props: Dict[str, str] = {}
        for line in out.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                props[k.strip()] = v.strip()
        load = props.get("LoadState", "")
        active = props.get("ActiveState", "")
        sub = props.get("SubState", "")
        if load == "not-found":
            return ServiceInfo(key, label, "not_found", "unit not installed")
        if active == "active":
            return ServiceInfo(key, label, "active", sub or "running")
        if active == "activating":
            return ServiceInfo(key, label, "activating", sub or "starting")
        if active == "failed":
            return ServiceInfo(key, label, "failed", sub or "failed")
        if active in ("inactive", "deactivating"):
            return ServiceInfo(key, label, "inactive", sub or "stopped")
        if rc != 0:
            first_err = next((ln.strip() for ln in err_out.splitlines() if ln.strip()), "")
            return ServiceInfo(key, label, "unknown", first_err or f"exit {rc}")
        return ServiceInfo(key, label, "unknown", active or "unknown")

    def check_services(self) -> List[ServiceInfo]:
        if self.platform == "linux":
            return [
                self._query_systemd_unit("guard", "guard", "opencode-unlimited-guard.service", user=True),
                self._query_systemd_unit("keeper", "keeper", "opencode-unlimited-keeper.service", user=False),
                self._query_systemd_unit("warp-svc", "warp-svc", "warp-svc.service", user=False),
            ]
        if self.platform == "macos":
            services: List[ServiceInfo] = []
            rc, out, err_out, run_err = run_cmd(["launchctl", "list"], timeout=4.0)
            if run_err:
                services.append(ServiceInfo("launchd", "launchd", "unavailable", run_err))
            else:
                matched = False
                for line in out.splitlines():
                    parts = line.split()
                    if parts and parts[-1] in ("opencode-unlimited", "com.openhop.agent", "cfd.openhop.agent"):
                        matched = True
                        break
                if matched:
                    services.append(ServiceInfo("launchd", "launchd", "active", "agent loaded"))
                elif self.launchd_plist.exists():
                    services.append(ServiceInfo("launchd", "launchd", "inactive", "plist not loaded"))
                else:
                    services.append(ServiceInfo("launchd", "launchd", "not_found", "plist missing"))
            return services

        # Windows
        svcs: List[ServiceInfo] = []
        rc, out, _, run_err = run_cmd(
            ["tasklist", "/FI", "IMAGENAME eq openhop.exe", "/NH"],
            timeout=4.0,
        )
        if run_err:
            svcs.append(ServiceInfo("openhop", "openhop.exe", "unknown", run_err))
        elif rc == 0 and "openhop.exe" in out.lower():
            svcs.append(ServiceInfo("openhop", "openhop.exe", "active", "running"))
        else:
            svcs.append(ServiceInfo("openhop", "openhop.exe", "inactive", "stopped"))

        rc2, out2, _, run_err2 = run_cmd(["sc", "query", "warp-svc"], timeout=4.0)
        if run_err2:
            svcs.append(ServiceInfo("warp-svc", "warp-svc", "unknown", run_err2))
        elif "RUNNING" in out2:
            svcs.append(ServiceInfo("warp-svc", "warp-svc", "active", "running"))
        elif "STOPPED" in out2:
            svcs.append(ServiceInfo("warp-svc", "warp-svc", "inactive", "stopped"))
        else:
            svcs.append(ServiceInfo("warp-svc", "warp-svc", "not_found", "not installed"))
        return svcs

    def _find_latest_log(self) -> Optional[Path]:
        log_dir = self.opencode_log_dir
        if not log_dir or not log_dir.exists():
            return None
        if log_dir.is_file():
            return log_dir
        direct = log_dir / "opencode.log"
        candidates: List[Path] = []
        if direct.exists():
            candidates.append(direct)
        try:
            for p in log_dir.glob("*.log"):
                if p.is_file() and p != direct:
                    candidates.append(p)
        except OSError:
            pass
        if not candidates:
            return None
        return max(candidates, key=lambda p: p.stat().st_mtime)

    @staticmethod
    def _parse_log_entry(line: str) -> Tuple[Optional[str], str]:
        """Extract clean (local_timestamp, human_message) from logfmt or plain log lines."""
        ts_display: Optional[str] = None
        ts_m = re.search(r'\btimestamp=([^\s"]+)', line)
        if ts_m:
            raw_ts = ts_m.group(1)
            try:
                iso = raw_ts.replace("Z", "+00:00")
                dt = datetime.fromisoformat(iso)
                if dt.tzinfo is not None:
                    dt = dt.astimezone()
                ts_display = dt.strftime("%H:%M:%S")
            except ValueError:
                ts_display = raw_ts[:19]
        else:
            m = Dashboard.TIMESTAMP_RE.search(line)
            if m:
                ts_display = m.group(1)

        cause_m = re.search(r'\bcause="([^"]+)"', line)
        msg_m = re.search(r'\bmessage="([^"]+)"', line)
        if cause_m:
            return ts_display, cause_m.group(1)
        if msg_m:
            return ts_display, msg_m.group(1)
        return ts_display, line.strip()

    def check_quota_hits(self) -> None:
        log_file = self._find_latest_log()
        if log_file is None:
            with self.lock:
                self.opencode_log_file = None
                self.quota_hit_count = 0
                self.last_quota_hit = None
                self.last_quota_ts = None
                self.log_tail_lines = []
            return

        try:
            size = log_file.stat().st_size
            read_len = min(size, 524288)  # 512KB fast tail scan
            with log_file.open("rb") as fh:
                if size > read_len:
                    fh.seek(size - read_len)
                raw = fh.read(read_len)
            text = raw.decode("utf-8", errors="replace")
            lines = text.splitlines()
            if size > read_len and lines:
                lines = lines[1:]  # drop partial first line
        except OSError:
            with self.lock:
                self.opencode_log_file = log_file
                self.log_tail_lines = []
            return

        matches: List[str] = []
        for line in lines:
            if any(pat.search(line) for pat in self.QUOTA_PATTERNS):
                cleaned = line.strip()
                if cleaned:
                    matches.append(cleaned)

        last_raw = matches[-1] if matches else None
        last_ts = None
        last_hit = None
        if last_raw:
            last_ts, last_hit = self._parse_log_entry(last_raw)

        prev_seen = self.last_seen_quota_line
        with self.lock:
            self.opencode_log_file = log_file
            self.quota_hit_count = len(matches)
            self.last_quota_hit = last_hit
            self.last_quota_ts = last_ts
            self.log_tail_lines = lines[-200:]
            self.last_seen_quota_line = last_raw

        if last_raw and prev_seen is not None and last_raw != prev_seen:
            self.add_activity("warn", f"Quota hit detected: {(last_hit or last_raw)[:60]}")

    def check_guard_state(self) -> None:
        if self.platform == "windows":
            return
        try:
            if not self.guard_state_file.exists():
                return
            data = json.loads(self.guard_state_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            hops = data.get("hops")
            blacklist = data.get("blacklist")
            with self.lock:
                if isinstance(hops, int) and hops >= 0:
                    self.guard_hops = hops
                if isinstance(blacklist, list):
                    self.guard_burnt_count = len([x for x in blacklist if x])
        except (OSError, ValueError, TypeError):
            pass

    def refresh(self, force_egress: bool = False) -> None:
        t0 = time.monotonic()
        with self.lock:
            if self.refreshing:
                return
            self.refreshing = True
        try:
            self.resolve_paths()
            proxy_ok = self.check_proxy_port()
            mode, mode_detail = self.check_mode()
            services = self.check_services()
            with self.lock:
                self.proxy_open = proxy_ok
                self.mode = mode
                self.mode_detail = mode_detail
                self.services = services
            self.check_warp_status(force_egress=force_egress)
            self.check_guard_state()
            self.check_quota_hits()
        finally:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            with self.lock:
                self.refreshing = False
                self.last_refresh_at = time.monotonic()
                self.last_refresh_duration_ms = elapsed_ms

    def start_background_refresh(self, force_egress: bool = False) -> None:
        with self.lock:
            if self.refreshing:
                return
        threading.Thread(target=self.refresh, args=(force_egress,), daemon=True).start()

    # -----------------------------------------------------------------------
    # Background actions
    # -----------------------------------------------------------------------

    def _run_action_async(self, label: str, fn: Callable[[], None]) -> None:
        with self.lock:
            if self.busy_action:
                self.set_status(f"Busy: {self.busy_action} is still running", "warn", 3.0)
                return
            self.busy_action = label
        self.set_status(f"{label}…", "info", 120.0)

        def worker() -> None:
            try:
                fn()
            except Exception as exc:
                self.add_activity("error", f"{label} error: {exc}")
                self.set_status(f"{label} failed: {exc}", "error", 6.0)
            finally:
                with self.lock:
                    self.busy_action = None

        threading.Thread(target=worker, daemon=True).start()

    def _record_command(self, title: str, cmd_display: str, rc: Optional[int], out: str, err: str, run_err: Optional[str], duration: float) -> CommandResult:
        parts = []
        if out.strip():
            parts.append(out.rstrip())
        if err.strip():
            parts.append(err.rstrip())
        if run_err:
            parts.append(f"Error: {run_err}")
        body = "\n".join(parts) if parts else "(no output)"
        result = CommandResult(
            title=title,
            command=cmd_display,
            returncode=rc,
            output=body,
            duration_s=duration,
            timestamp=datetime.now().strftime("%H:%M:%S"),
        )
        with self.lock:
            self.last_command = result
        return result

    def action_hop(self) -> None:
        if not self.hop_bin or not self.hop_bin.exists():
            msg = "opencode-unlimited-hop not found — run installer first" if self.platform != "windows" else "openhop.exe not found"
            self.add_activity("error", msg)
            self.set_status(msg, "error", 6.0)
            return

        def task() -> None:
            argv = [str(self.hop_bin), "--hop"] if self.platform == "windows" else [str(self.hop_bin)]
            t0 = time.monotonic()
            rc, out, err, run_err = run_cmd(argv, timeout=60.0)
            res = self._record_command("Hop (new IP)", " ".join(argv), rc, out, err, run_err, time.monotonic() - t0)
            if rc == 0:
                with self.lock:
                    self.rotation_count += 1
                    self.last_hop_ts = datetime.now().strftime("%H:%M:%S")
                    self.last_egress_check = 0.0
                self._save_state()
                self.add_activity("ok", f"Hop completed in {res.duration_s:.1f}s")
                self.set_status(f"Hop completed ({res.duration_s:.1f}s) — refreshing IP", "ok", 5.0)
            else:
                reason = run_err or f"exit code {rc}"
                self.add_activity("error", f"Hop failed ({reason})")
                self.set_status(f"Hop failed ({reason}) — press [o] for output", "error", 7.0)
                with self.lock:
                    self.view = "output"
                    self.scroll_offset = 0
                    self._needs_full_clear = True
            self.refresh(force_egress=True)

        self._run_action_async("Hopping to new IP", task)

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
            res = self._record_command("Health check (doctor)", " ".join(argv), rc, out, err, run_err, time.monotonic() - t0)
            level = "ok" if rc == 0 else "error"
            summary = f"Doctor finished (exit {rc})" if rc is not None else f"Doctor error: {run_err}"
            self.add_activity(level, f"{summary} in {res.duration_s:.1f}s")
            self.set_status(summary, level, 5.0)
            with self.lock:
                self.view = "output"
                self.scroll_offset = 0
                self._needs_full_clear = True

        self._run_action_async("Running doctor", task)

    def action_toggle(self) -> None:
        target = "account" if self.mode == "unlimited" else "unlimited"
        if not self.toggle_script or not self.toggle_script.exists():
            msg = "toggle script not found (expected installers/toggle.sh)" if self.platform != "windows" else "toggle.ps1 not found"
            self.add_activity("error", msg)
            self.set_status(msg, "error", 6.0)
            return
        self.pending_confirm = (
            f"Switch mode from {self.mode} to {target}?",
            lambda: self._execute_toggle(target),
        )

    def _execute_toggle(self, target: str) -> None:
        script = self.toggle_script
        if script is None:
            return

        def task() -> None:
            if self.platform == "windows":
                argv = ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script), target]
            else:
                argv = ["bash", str(script), target]
            t0 = time.monotonic()
            rc, out, err, run_err = run_cmd(argv, timeout=90.0)
            res = self._record_command(f"Toggle mode → {target}", " ".join(argv), rc, out, err, run_err, time.monotonic() - t0)
            if rc == 0:
                self.add_activity("ok", f"Switched mode to {target} ({res.duration_s:.1f}s)")
                self.set_status(f"Mode switched to {target}", "ok", 5.0)
            else:
                reason = run_err or f"exit code {rc}"
                self.add_activity("error", f"Mode toggle failed ({reason})")
                self.set_status(f"Toggle failed ({reason}) — press [o] for output", "error", 7.0)
                with self.lock:
                    self.view = "output"
                    self.scroll_offset = 0
                    self._needs_full_clear = True
            self.refresh(force_egress=True)

        self._run_action_async(f"Switching to {target} mode", task)

    def action_connect(self) -> None:
        if not self.warp_cli or not self.warp_cli.exists():
            self.add_activity("error", "warp-cli not installed")
            self.set_status("warp-cli not installed", "error", 5.0)
            return

        def task() -> None:
            t0 = time.monotonic()
            rc, out, err, run_err = self._warp_cmd("connect", timeout=20.0)
            self._record_command("WARP connect", f"{self.warp_cli} --accept-tos connect", rc, out, err, run_err, time.monotonic() - t0)
            if rc == 0:
                self.add_activity("ok", "WARP connect requested")
                self.set_status("WARP connect requested", "ok", 4.0)
            else:
                msg = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                self.add_activity("error", f"WARP connect failed: {msg}")
                self.set_status(f"Connect failed: {msg[:60]}", "error", 6.0)
            with self.lock:
                self.last_egress_check = 0.0
            self.refresh(force_egress=True)

        self._run_action_async("Connecting WARP", task)

    def action_disconnect(self) -> None:
        if not self.warp_cli or not self.warp_cli.exists():
            self.add_activity("error", "warp-cli not installed")
            self.set_status("warp-cli not installed", "error", 5.0)
            return

        def task() -> None:
            t0 = time.monotonic()
            rc, out, err, run_err = self._warp_cmd("disconnect", timeout=20.0)
            self._record_command("WARP disconnect", f"{self.warp_cli} --accept-tos disconnect", rc, out, err, run_err, time.monotonic() - t0)
            if rc == 0:
                with self.lock:
                    self.egress_ip = ""
                    self.egress_meta = ""
                    self.egress_latency_ms = None
                    self.connected_since = None
                self.add_activity("ok", "WARP disconnected")
                self.set_status("WARP disconnected", "ok", 4.0)
            else:
                msg = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                self.add_activity("error", f"WARP disconnect failed: {msg}")
                self.set_status(f"Disconnect failed: {msg[:60]}", "error", 6.0)
            self.refresh(force_egress=False)

        self._run_action_async("Disconnecting WARP", task)

    def action_fix_proxy(self) -> None:
        if not self.warp_cli or not self.warp_cli.exists():
            self.add_activity("error", "warp-cli not installed")
            self.set_status("warp-cli not installed", "error", 5.0)
            return

        def task() -> None:
            t0 = time.monotonic()
            logs: List[str] = []
            errors = 0

            if self.platform == "linux":
                rc, out, err, run_err = run_cmd(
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
                (f"proxy port {self.PROXY_PORT}", ("proxy", "port", str(self.PROXY_PORT)), 10.0),
                ("connect", ("connect",), 15.0),
            ):
                rc, out, err, run_err = self._warp_cmd(*args, timeout=timeout)
                if rc == 0:
                    logs.append(f"{label}: ok")
                else:
                    errors += 1
                    detail = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                    logs.append(f"{label}: failed ({detail})")

            listening = False
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if self.check_proxy_port():
                    listening = True
                    break
                time.sleep(0.5)

            if listening:
                logs.append(f"port {self.PROXY_PORT}: listening")
            else:
                errors += 1
                logs.append(f"port {self.PROXY_PORT}: not listening after 10s")

            self._record_command(
                "Fix WARP proxy",
                f"warp-cli MASQUE + proxy :{self.PROXY_PORT}",
                0 if errors == 0 else 1,
                "\n".join(logs),
                "",
                None,
                time.monotonic() - t0,
            )
            with self.lock:
                self.last_egress_check = 0.0
            if errors == 0:
                self.add_activity("ok", f"WARP proxy fixed (MASQUE, :{self.PROXY_PORT} listening)")
                self.set_status(f"WARP proxy ready on :{self.PROXY_PORT}", "ok", 5.0)
            else:
                self.add_activity("error", f"Fix proxy failed — {logs[-1]}")
                self.set_status("Fix proxy failed — press [o] for details", "error", 7.0)
                with self.lock:
                    self.view = "output"
                    self.scroll_offset = 0
                    self._needs_full_clear = True
            self.refresh(force_egress=True)

        self._run_action_async(f"Fixing WARP proxy (:{self.PROXY_PORT})", task)

    def action_start_services(self) -> None:
        def task() -> None:
            t0 = time.monotonic()
            logs: List[str] = []
            errors = 0
            if self.platform == "windows":
                if not self.openhop_exe or not self.openhop_exe.exists():
                    self.add_activity("error", "openhop.exe not found")
                    self.set_status("openhop.exe not found", "error", 5.0)
                    return
                try:
                    subprocess.Popen(
                        [str(self.openhop_exe), "--tray"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    logs.append(f"Launched {self.openhop_exe} --tray")
                except OSError as exc:
                    errors += 1
                    logs.append(f"Failed to launch openhop.exe: {exc}")
            elif self.platform == "linux":
                for label, argv in (
                    ("keeper", ["sudo", "-n", "systemctl", "start", "opencode-unlimited-keeper.service"]),
                    ("guard", ["systemctl", "--user", "start", "opencode-unlimited-guard.service"]),
                ):
                    rc, out, err, run_err = run_cmd(argv, timeout=15.0)
                    if rc == 0:
                        logs.append(f"{label}: started")
                    else:
                        errors += 1
                        detail = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                        if "password is required" in detail.lower():
                            detail = "sudo password required (configure /etc/sudoers.d/opencode-unlimited)"
                        logs.append(f"{label}: failed ({detail})")
            else:
                if not self.launchd_plist.exists():
                    self.add_activity("error", f"Missing {short_path(self.launchd_plist)}")
                    self.set_status("launchd plist not found", "error", 5.0)
                    return
                rc, out, err, run_err = run_cmd(["launchctl", "load", str(self.launchd_plist)], timeout=10.0)
                if rc == 0:
                    logs.append("launchd agent loaded")
                else:
                    errors += 1
                    logs.append(err.strip() or out.strip() or run_err or f"exit {rc}")

            self._record_command(
                "Start services",
                "start openhop services",
                0 if errors == 0 else 1,
                "\n".join(logs),
                "",
                None,
                time.monotonic() - t0,
            )
            if errors == 0:
                self.add_activity("ok", "Services started")
                self.set_status("Services started", "ok", 4.0)
            else:
                self.add_activity("error", logs[0] if logs else "Failed to start services")
                self.set_status("Service start failed — press [o] for details", "error", 6.0)
            self.refresh(force_egress=True)

        self._run_action_async("Starting services", task)

    def action_stop_services(self) -> None:
        self.pending_confirm = (
            "Stop openhop background services?",
            self._execute_stop_services,
        )

    def _execute_stop_services(self) -> None:
        def task() -> None:
            t0 = time.monotonic()
            logs: List[str] = []
            errors = 0
            if self.platform == "windows":
                rc, out, err, run_err = run_cmd(["taskkill", "/F", "/IM", "openhop.exe"], timeout=10.0)
                if rc == 0:
                    logs.append("openhop.exe stopped")
                else:
                    errors += 1
                    logs.append(err.strip() or out.strip() or run_err or f"exit {rc}")
            elif self.platform == "linux":
                for label, argv in (
                    ("guard", ["systemctl", "--user", "stop", "opencode-unlimited-guard.service"]),
                    ("keeper", ["sudo", "-n", "systemctl", "stop", "opencode-unlimited-keeper.service"]),
                ):
                    rc, out, err, run_err = run_cmd(argv, timeout=15.0)
                    if rc == 0:
                        logs.append(f"{label}: stopped")
                    else:
                        errors += 1
                        detail = (err.strip() or out.strip() or run_err or f"exit {rc}").splitlines()[0]
                        if "password is required" in detail.lower():
                            detail = "sudo password required (configure /etc/sudoers.d/opencode-unlimited)"
                        logs.append(f"{label}: failed ({detail})")
            else:
                if not self.launchd_plist.exists():
                    logs.append(f"plist not found: {short_path(self.launchd_plist)}")
                    errors += 1
                else:
                    rc, out, err, run_err = run_cmd(["launchctl", "unload", str(self.launchd_plist)], timeout=10.0)
                    if rc == 0:
                        logs.append("launchd agent unloaded")
                    else:
                        errors += 1
                        logs.append(err.strip() or out.strip() or run_err or f"exit {rc}")

            self._record_command(
                "Stop services",
                "stop openhop services",
                0 if errors == 0 else 1,
                "\n".join(logs),
                "",
                None,
                time.monotonic() - t0,
            )
            if errors == 0:
                self.add_activity("ok", "Services stopped")
                self.set_status("Services stopped", "ok", 4.0)
            else:
                self.add_activity("error", logs[0] if logs else "Failed to stop services")
                self.set_status("Service stop failed — press [o] for details", "error", 6.0)
            self.refresh(force_egress=False)

        self._run_action_async("Stopping services", task)

    def action_refresh(self) -> None:
        self.set_status("Refreshing status…", "info", 2.0)
        self.add_activity("info", "Manual refresh requested")
        self.start_background_refresh(force_egress=True)

    def action_open_logs(self) -> None:
        self.view = "logs"
        self.scroll_offset = 0
        self._needs_full_clear = True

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

    # -----------------------------------------------------------------------
    # Rendering
    # -----------------------------------------------------------------------

    def _status_badge(self, state: str) -> Tuple[str, str]:
        mapping = {
            "connected": ("● Connected", "ok"),
            "active": ("● Active", "ok"),
            "connecting": ("◐ Connecting", "warn"),
            "activating": ("◐ Starting", "warn"),
            "disconnected": ("○ Disconnected", "warn"),
            "inactive": ("○ Inactive", "fg_sec"),
            "not_found": ("○ Not installed", "fg_muted"),
            "not_installed": ("○ Not installed", "fg_muted"),
            "daemon_down": ("✕ Daemon down", "err"),
            "tos_required": ("◐ ToS required", "warn"),
            "unregistered": ("◐ Unregistered", "warn"),
            "failed": ("✕ Failed", "err"),
            "error": ("✕ Error", "err"),
            "timeout": ("✕ Timeout", "err"),
            "unavailable": ("– Unavailable", "fg_muted"),
        }
        return mapping.get(state, (f"? {state.replace('_', ' ').title()}", "fg_muted"))

    def _mode_tag(self) -> str:
        if self.mode == "unlimited":
            return style("● unlimited", "ok")
        if self.mode == "account":
            return style("◐ account", "warn")
        if self.mode == "uninstalled":
            return style("○ uninstalled", "fg_muted")
        return style("? unknown", "fg_muted")

    def _render_header(self, width: int) -> List[str]:
        now_str = datetime.now().strftime("%H:%M:%S")
        left = f"{style('sethop', 'fg_bright', 'bold')}  {self._mode_tag()}  {style('·', 'fg_muted')}  {style(self.platform, 'fg_sec')}"

        if self.paused:
            refresh_tag = style("paused", "warn")
        elif getattr(self, "_snapshot_mode", False):
            refresh_tag = style("snapshot", "fg_muted")
        elif self.refreshing:
            frame = SPINNER_FRAMES[self.spin_idx % len(SPINNER_FRAMES)]
            refresh_tag = style(f"{frame} sync", "accent")
        else:
            rem = max(0, int(round(self.refresh_interval - (time.monotonic() - self.last_refresh_at))))
            refresh_tag = style(f"{int(self.refresh_interval)}s", "fg_muted") if self.last_refresh_at == 0 else style(f"next {rem}s", "fg_muted")

        view_label = ""
        if self.view != "main":
            view_label = style(f"[{self.view}]", "accent") + "  "

        right = f"{view_label}{refresh_tag}  {style(now_str, 'fg_sec')}"
        gap = width - visible_len(left) - visible_len(right)
        if gap < 2:
            line = pad_ansi(left, max(1, width - visible_len(right) - 2)) + "  " + right
        else:
            line = left + (" " * gap) + right

        # Record header hit-boxes (row 1, 1-indexed)
        right_start = width - visible_len(right) + 1
        if view_label:
            vl_w = visible_len(view_label)
            self.hit_boxes.append(HitBox(1, right_start, right_start + vl_w - 1, "back"))
            rt_start = right_start + vl_w
        else:
            rt_start = right_start
        rt_w = visible_len(refresh_tag)
        if rt_w > 0 and not getattr(self, "_snapshot_mode", False):
            self.hit_boxes.append(HitBox(1, rt_start, rt_start + rt_w - 1, "toggle_pause"))

        return [
            pad_ansi(line, width),
            style("─" * width, "border"),
        ]

    def _render_warp_panel(self, width: int, height: int) -> List[str]:
        badge_text, badge_color = self._status_badge(self.warp_status)
        if self.warp_status == "connected" and self.egress_ip:
            ip_str = style(self.egress_ip, "accent", "bold")
            if self.egress_latency_ms is not None:
                ip_str += style(f"  {self.egress_latency_ms}ms", "fg_muted")
        elif self.warp_status == "connected":
            ip_str = style("probing…", "fg_muted")
        else:
            ip_str = style("—", "fg_muted")

        uptime_str = (
            style(format_duration(time.monotonic() - self.connected_since), "fg")
            if self.connected_since is not None
            else style("—", "fg_muted")
        )

        if self.proxy_open is True:
            proxy_str = style(f"● :{self.PROXY_PORT} listening", "ok")
        elif self.proxy_open is False:
            if self.mode == "unlimited" and self.warp_mode == "warp":
                proxy_str = style(f"✕ :{self.PROXY_PORT} closed (mode=warp · [f] fix)", "err")
            elif self.mode == "unlimited" and self.warp_protocol == "wireguard":
                proxy_str = style(f"✕ :{self.PROXY_PORT} closed (wireguard · [f] fix)", "err")
            else:
                proxy_str = style(f"○ :{self.PROXY_PORT} closed", "fg_muted")
        else:
            proxy_str = style("—", "fg_muted")

        detail_str = self.warp_detail or "—"
        if self.warp_status == "connected" and self.egress_meta:
            detail_str = self.egress_meta

        inner = width - 4
        lbl_w = 9
        val_w = max(8, inner - lbl_w)

        def row(lbl: str, val: str) -> str:
            return pad_ansi(style(lbl, "fg_sec"), lbl_w) + truncate_ansi(val, val_w)

        body = [
            row("Status", style(badge_text, badge_color)),
            row("Detail", style(detail_str, "fg_muted")),
            row("Egress", ip_str),
            row("Uptime", uptime_str),
            row("Proxy", proxy_str),
        ]
        meta = style(f"{self.last_refresh_duration_ms}ms", "fg_muted") if self.last_refresh_at else ""
        return make_box("WARP link", body, width, right_meta=meta, height=height)

    def _render_services_panel(self, width: int, height: int) -> List[str]:
        inner = width - 4
        lbl_w = 11
        state_w = 15
        note_w = max(0, inner - lbl_w - state_w)

        body: List[str] = []
        if not self.services:
            body.append(style("No service status available", "fg_muted"))
        else:
            for svc in self.services:
                badge_text, badge_color = self._status_badge(svc.state)
                line = (
                    pad_ansi(style(svc.label, "fg"), lbl_w)
                    + pad_ansi(style(badge_text, badge_color), state_w)
                )
                if note_w >= 11 and svc.note:
                    line += style(truncate_ansi(svc.note, note_w), "fg_muted")
                body.append(line)

        # Add mode / shim row aligned to same grid (omit blank spacer if tight height=6)
        if body and (height is None or height >= 7):
            body.append("")
        mode_lbl = pad_ansi(style("Mode", "fg_sec"), lbl_w)
        if self.mode == "unlimited":
            mode_val = style("● unlimited", "ok")
        elif self.mode == "account":
            mode_val = style("◐ account", "warn")
        elif self.mode == "uninstalled":
            mode_val = style("○ uninstalled", "fg_muted")
        else:
            mode_val = style("? unknown", "fg_muted")
        mode_line = mode_lbl + pad_ansi(mode_val, state_w)
        if note_w >= 11 and self.mode_detail:
            mode_line += style(truncate_ansi(self.mode_detail, note_w), "fg_muted")
        body.append(mode_line)

        active_n = sum(1 for s in self.services if s.state == "active")
        meta = style(f"{active_n}/{len(self.services)} up", "fg_muted") if self.services else ""
        return make_box("Services", body, width, right_meta=meta, height=height)

    def _render_telemetry_panel(self, width: int) -> List[str]:
        inner = width - 4
        # 3 clean tabular stats row (no decorative progress bars)
        col_w = max(12, inner // 3)
        rot_total = max(self.rotation_count, self.guard_hops or 0)
        rot_str = f"{rot_total} ({self.guard_burnt_count} burnt)" if self.guard_burnt_count > 0 else str(rot_total)
        stats_line = (
            pad_ansi(style("Rotations ", "fg_sec") + style(rot_str, "fg_bright", "bold"), col_w)
            + pad_ansi(
                style("Quota hits ", "fg_sec")
                + style(str(self.quota_hit_count), "warn" if self.quota_hit_count > 0 else "fg_bright", "bold"),
                col_w,
            )
            + pad_ansi(
                style("Last hop ", "fg_sec") + style(self.last_hop_ts or "—", "fg" if self.last_hop_ts else "fg_muted"),
                max(8, inner - 2 * col_w),
            )
        )

        log_disp = short_path(self.opencode_log_file) if self.opencode_log_file else "no OpenCode log found"
        log_line = pad_ansi(style("Log", "fg_sec"), 11) + style(truncate_ansi(log_disp, max(8, inner - 11)), "fg_muted")

        if self.last_quota_hit:
            q_prefix = f"{self.last_quota_ts}  " if self.last_quota_ts else ""
            q_text = style(truncate_ansi(q_prefix + self.last_quota_hit, max(8, inner - 11)), "warn")
        else:
            q_text = style("No quota hits detected", "fg_muted")
        quota_line = pad_ansi(style("Last quota", "fg_sec"), 11) + q_text

        body = [stats_line, log_line, quota_line]
        return make_box("Telemetry", body, width)

    def _render_activity_panel(self, width: int, max_rows: int = 5) -> List[str]:
        inner = width - 4
        all_entries = list(reversed(list(self.activity)))
        total = len(all_entries)
        max_scroll = max(0, total - max_rows)
        self.activity_scroll = max(0, min(self.activity_scroll, max_scroll))
        entries = all_entries[self.activity_scroll : self.activity_scroll + max_rows]
        body: List[str] = []
        level_colors = {"ok": "ok", "warn": "warn", "error": "err", "info": "fg_sec"}
        for entry in entries:
            c = level_colors.get(entry.level, "fg_sec")
            ts = style(entry.timestamp, "fg_muted")
            lvl = pad_ansi(style(entry.level, c), 6)
            msg = truncate_ansi(entry.message, max(8, inner - 17))
            body.append(f"{ts}  {lvl} {style(msg, 'fg')}")
        if not body:
            body.append(style("No events yet", "fg_muted"))
        if total > max_rows:
            pos = f"{self.activity_scroll + 1}-{min(total, self.activity_scroll + max_rows)}/{total}"
            meta = style(f"{pos} · [l] all", "fg_muted")
        else:
            meta = style("[l] all", "fg_muted")
        return make_box("Activity", body, width, right_meta=meta, height=max_rows + 2)

    def _render_action_bar(self, width: int) -> Tuple[List[str], List[Tuple[int, int, int, int]]]:
        """Interactive keycap action bar wrapped cleanly across rows.

        Returns (lines, spans) where each span is (row_offset, col_start_1idx, col_end_1idx, action_idx).
        """
        tokens: List[Tuple[int, str]] = []
        for idx, action in enumerate(QUICK_ACTIONS):
            is_sel = idx == self.selected_action
            if is_sel:
                tok = style(f" {action.key} {action.label} ", "accent_sel", "bold")
            else:
                tok = f"{style('[' + action.key + ']', 'accent')} {style(action.label, 'fg_sec')}"
            tokens.append((idx, tok))

        sep = "  "
        lines: List[str] = []
        spans: List[Tuple[int, int, int, int]] = []
        current = ""
        row_idx = 0
        col = 1
        for idx, tok in tokens:
            tw = visible_len(tok)
            if not current:
                current = tok
                spans.append((row_idx, 1, tw, idx))
                col = 1 + tw
            elif visible_len(current) + len(sep) + tw <= width:
                current += sep + tok
                start = col + len(sep)
                spans.append((row_idx, start, start + tw - 1, idx))
                col = start + tw
            else:
                lines.append(pad_ansi(current, width))
                row_idx += 1
                current = tok
                spans.append((row_idx, 1, tw, idx))
                col = 1 + tw
        if current:
            lines.append(pad_ansi(current, width))
        return lines, spans

    def _render_status_line(self, width: int, status_row: int = 0) -> str:
        if self.pending_confirm is not None:
            prompt, _ = self.pending_confirm
            prefix = style("Confirm: ", "warn", "bold") + style(prompt, "fg_bright") + "  "
            yes_tok = style("[y] yes", "ok", "bold")
            mid_sep = "  "
            no_tok = style("[n / Esc] cancel", "fg_sec")
            if status_row > 0:
                yes_start = visible_len(prefix) + 1
                yes_end = yes_start + visible_len(yes_tok) - 1
                no_start = yes_end + 1 + len(mid_sep)
                no_end = no_start + visible_len(no_tok) - 1
                self.hit_boxes.append(HitBox(status_row, yes_start, yes_end, "confirm_yes"))
                self.hit_boxes.append(HitBox(status_row, no_start, no_end, "confirm_no"))
            return pad_ansi(prefix + yes_tok + mid_sep + no_tok, width)

        if self.busy_action:
            frame = SPINNER_FRAMES[self.spin_idx % len(SPINNER_FRAMES)]
            msg = style(f"{frame} {self.busy_action}…", "accent")
            return pad_ansi(msg, width)

        if self.status_message and time.monotonic() < self.status_until:
            c = {"ok": "ok", "warn": "warn", "error": "err", "info": "accent"}.get(self.status_level, "fg_sec")
            return pad_ansi(style(self.status_message, c), width)

        hint = "Click or Tab/←→ · Scroll lists · [o] output · [p] pause · [q] quit"
        return pad_ansi(style(hint, "fg_muted"), width)

    def _render_main_view(self, width: int, height: int) -> List[str]:
        lines: List[str] = []
        lines.extend(self._render_header(width))
        two_col = width >= 72
        compact = height <= 25 or (not two_col and height <= 32)
        if not compact:
            lines.append("")

        panel_h = 7  # 5 body lines + 2 borders (exact equal height)
        action_bar, action_spans = self._render_action_bar(width)
        footer_len = len(action_bar) + 2

        if two_col:
            gap = 2
            left_w = (width - gap) // 2
            right_w = width - gap - left_w
            left = self._render_warp_panel(left_w, panel_h)
            right = self._render_services_panel(right_w, panel_h)
            lines.extend(join_columns(left, right, left_w, right_w, gap=gap))
        else:
            svc_h = 6 if (len(action_bar) > 3 and height <= 27) else panel_h
            lines.extend(self._render_warp_panel(width, panel_h))
            if not compact:
                lines.append("")
            lines.extend(self._render_services_panel(width, svc_h))

        if not compact:
            lines.append("")
        tel_start_row = len(lines) + 1
        tel_box = self._render_telemetry_panel(width)
        lines.extend(tel_box)
        for r in range(tel_start_row, tel_start_row + len(tel_box)):
            self.hit_boxes.append(HitBox(r, 1, width, "open_opencode_logs"))

        # Exact vertical budget so action bar + divider + status line are NEVER clipped
        spacer_before_activity = 0 if compact else 1
        spacer_before_footer = 0 if compact else 1
        avail_for_activity = (
            height
            - len(lines)
            - footer_len
            - spacer_before_footer
        )
        # Activity box needs at least 1 border top + 2 event rows + 1 border bottom + optional spacer
        if avail_for_activity >= 4 + spacer_before_activity:
            max_rows = min(8, avail_for_activity - 2 - spacer_before_activity)
            if max_rows >= 2:
                if spacer_before_activity:
                    lines.append("")
                act_start_row = len(lines) + 1
                act_box = self._render_activity_panel(width, max_rows=max_rows)
                lines.extend(act_box)
                for r in range(act_start_row, act_start_row + len(act_box)):
                    self.hit_boxes.append(HitBox(r, 1, width, "open_activity_logs"))

        if spacer_before_footer:
            lines.append("")
        bar_start_row = len(lines) + 1
        for row_off, c_start, c_end, act_idx in action_spans:
            self.hit_boxes.append(HitBox(bar_start_row + row_off, c_start, c_end, f"action:{act_idx}"))
        lines.extend(action_bar)
        lines.append(style("─" * width, "border"))
        status_row = len(lines) + 1
        lines.append(self._render_status_line(width, status_row=status_row))
        return lines

    def _render_scrollable_box(
        self,
        title: str,
        raw_lines: List[str],
        width: int,
        body_height: int,
        right_meta: str = "",
        colorize_fn: Optional[Callable[[str], str]] = None,
    ) -> List[str]:
        total = len(raw_lines)
        max_scroll = max(0, total - body_height)
        self.scroll_offset = max(0, min(self.scroll_offset, max_scroll))
        visible = raw_lines[self.scroll_offset : self.scroll_offset + body_height]
        styled_lines = [colorize_fn(ln) if colorize_fn else ln for ln in visible]
        if not styled_lines:
            styled_lines = [style("(empty)", "fg_muted")]
        pos_meta = f"{self.scroll_offset + 1}-{min(total, self.scroll_offset + body_height)}/{total}" if total else "0/0"
        meta = f"{right_meta} · {pos_meta}" if right_meta else pos_meta
        return make_box(title, styled_lines, width, right_meta=meta, height=body_height + 2)

    def _render_output_view(self, width: int, height: int) -> List[str]:
        lines = self._render_header(width)
        lines.append("")
        res = self.last_command
        body_h = max(6, height - 9)
        if res is None:
            lines.extend(make_box("Command output", [style("No command has been run yet.", "fg_muted")], width, height=body_h + 2))
        else:
            rc_str = style("ok", "ok") if res.returncode == 0 else style(f"exit {res.returncode}", "err")
            header_meta = f"{res.timestamp} · {res.duration_s:.1f}s · {strip_ansi(rc_str)}"
            lines.append(pad_ansi(style("$ ", "accent") + style(res.command, "fg_sec"), width))
            wrapped = wrap_plain(strip_ansi(res.output), max(16, width - 6))
            lines.extend(self._render_scrollable_box(res.title, wrapped, width, body_h, right_meta=header_meta))

        lines.append("")
        lines.append(style("─" * width, "border"))
        footer = "Scroll · [↑↓/jk] · [PgUp/Dn] · [g/G] ends · [Esc/q] back"
        self.hit_boxes.append(HitBox(len(lines) + 1, 1, width, "back"))
        lines.append(pad_ansi(style(footer, "fg_muted"), width))
        return lines

    def _render_logs_view(self, width: int, height: int) -> List[str]:
        lines = self._render_header(width)
        lines.append("")

        tab_act = style(" Activity ", "accent_sel", "bold") if self.logs_tab == "activity" else style(" Activity ", "fg_sec")
        tab_oc = style(" OpenCode log ", "accent_sel", "bold") if self.logs_tab == "opencode" else style(" OpenCode log ", "fg_sec")
        tab_row = len(lines) + 1
        act_w = visible_len(tab_act)
        oc_start = act_w + 3
        oc_w = visible_len(tab_oc)
        self.hit_boxes.append(HitBox(tab_row, 1, act_w, "tab:activity"))
        self.hit_boxes.append(HitBox(tab_row, oc_start, oc_start + oc_w - 1, "tab:opencode"))
        lines.append(pad_ansi(f"{tab_act}  {tab_oc}   {style('[Tab] switch', 'fg_muted')}", width))

        body_h = max(6, height - 9)
        if self.logs_tab == "activity":
            raw = [
                f"{e.timestamp}  {e.level:<5}  {e.message}"
                for e in reversed(list(self.activity))
            ]

            def color_activity(ln: str) -> str:
                parts = ln.split("  ", 2)
                if len(parts) == 3:
                    ts, lvl, msg = parts
                    lc = {"ok": "ok", "warn": "warn", "error": "err"}.get(lvl.strip(), "fg_sec")
                    return f"{style(ts, 'fg_muted')}  {style(lvl, lc)}  {style(msg, 'fg')}"
                return style(ln, "fg")

            lines.extend(self._render_scrollable_box("Activity log", raw, width, body_h, colorize_fn=color_activity))
        else:
            wrapped: List[str] = []
            for raw_ln in self.log_tail_lines:
                wrapped.extend(wrap_plain(raw_ln, max(16, width - 6)))
            meta = short_path(self.opencode_log_file) if self.opencode_log_file else "no file"

            def color_oc(ln: str) -> str:
                if any(pat.search(ln) for pat in self.QUOTA_PATTERNS):
                    return style(ln, "warn")
                if "error" in ln.lower():
                    return style(ln, "err")
                return style(ln, "fg_sec")

            lines.extend(self._render_scrollable_box("OpenCode log", wrapped, width, body_h, right_meta=meta, colorize_fn=color_oc))

        lines.append("")
        lines.append(style("─" * width, "border"))
        footer = "Scroll · [Tab] tab · [r] refresh · [Esc/q/right-click] back"
        self.hit_boxes.append(HitBox(len(lines) + 1, 1, width, "back"))
        lines.append(pad_ansi(style(footer, "fg_muted"), width))
        return lines

    def _render_help_view(self, width: int, height: int) -> List[str]:
        lines = self._render_header(width)
        lines.append("")

        controls = [
            ("h", "Hop — force a fresh IP / identity"),
            ("d", "Doctor — run health check and inspect output"),
            ("t", "Toggle — switch between unlimited and account mode"),
            ("c / s", "Connect / disconnect Cloudflare WARP"),
            ("f", "Fix proxy — stop warp-taskbar & switch WARP to MASQUE proxy :40000"),
            ("1 / 0", "Start / stop openhop background services"),
            ("r", "Refresh all status checks and egress IP"),
            ("p", "Pause / resume auto-refresh timer"),
            ("+ / -", "Adjust auto-refresh interval (1s – 30s)"),
            ("l", "Open scrollable Activity & OpenCode logs"),
            ("o", "View output from the last command"),
            ("Tab / ←→", "Move focus across quick actions (Enter runs)"),
            ("Mouse", "Click actions/tabs/panels · Scroll lists · Right-click back"),
            ("? / Esc / q", "Toggle help / close overlay / quit"),
        ]

        def path_row(label: str, path: Optional[Path]) -> str:
            ok = path is not None and path.exists()
            dot = style("●", "ok") if ok else style("○", "fg_muted")
            txt = short_path(path) if ok else "missing"
            return f"{dot} {pad_ansi(style(label, 'fg'), 12)} {style(txt, 'fg_sec' if ok else 'fg_muted')}"

        diag_lines = [
            path_row("warp-cli", self.warp_cli),
            path_row("hop", self.hop_bin),
            path_row("doctor", self.doctor_bin),
            path_row("toggle", self.toggle_script),
            path_row("shim", self.openhop_shim if self.platform != "windows" else self.openhop_exe),
            path_row("opencode log", self.opencode_log_file),
            path_row("state file", self.state_file if self.state_file.exists() else None),
        ]

        ctrl_lines = [
            f"{pad_ansi(style(k, 'accent'), 12)} {style(desc, 'fg')}"
            for k, desc in controls
        ]

        raw_lines = [style("Controls", "fg_bright", "bold")] + ctrl_lines + ["", style("Environment paths", "fg_bright", "bold")] + diag_lines
        body_h = max(8, height - 8)
        lines.extend(self._render_scrollable_box("Help & diagnostics", raw_lines, width, body_h))

        lines.append("")
        lines.append(style("─" * width, "border"))
        self.hit_boxes.append(HitBox(len(lines) + 1, 1, width, "back"))
        lines.append(pad_ansi(style("Scroll · [↑↓/jk] · [Esc/q/?/click here] back", "fg_muted"), width))
        return lines

    def render_frame(self, width: int, height: int) -> List[str]:
        width = max(44, width)
        height = max(16, height)
        with self.lock:
            self.hit_boxes = []
            if self.view == "output":
                return self._render_output_view(width, height)
            if self.view == "logs":
                return self._render_logs_view(width, height)
            if self.view == "help":
                return self._render_help_view(width, height)
            return self._render_main_view(width, height)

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

    def render_once(self) -> str:
        """Non-interactive single snapshot render for --once mode."""
        self._snapshot_mode = True
        self.refresh(force_egress=True)
        try:
            term_w = shutil.get_terminal_size((96, 28)).columns
        except OSError:
            term_w = 96
        w = max(48, min(116, term_w))
        lines = self._render_header(w)
        lines.append("")
        panel_h = 7
        if w >= 72:
            gap = 2
            left_w = (w - gap) // 2
            right_w = w - gap - left_w
            lines.extend(
                join_columns(
                    self._render_warp_panel(left_w, panel_h),
                    self._render_services_panel(right_w, panel_h),
                    left_w,
                    right_w,
                    gap=gap,
                )
            )
        else:
            lines.extend(self._render_warp_panel(w, panel_h))
            lines.append("")
            lines.extend(self._render_services_panel(w, panel_h))
        lines.append("")
        lines.extend(self._render_telemetry_panel(w))
        return "\n".join(lines)

    # -----------------------------------------------------------------------
    # Input handling & main loop
    # -----------------------------------------------------------------------

    def handle_key(self, key: object) -> None:
        if not key:
            return
        name = getattr(key, "name", None)
        ch = str(key)
        low = ch.lower() if not name else ""

        # Confirmation banner takes precedence
        if self.pending_confirm is not None:
            _, callback = self.pending_confirm
            if low == "y" or name == "KEY_ENTER":
                self.pending_confirm = None
                callback()
            elif low == "n" or name == "KEY_ESCAPE":
                self.pending_confirm = None
                self.set_status("Cancelled", "info", 2.0)
            return

        # Sub-views share scroll & dismiss keys
        if self.view != "main":
            if name == "KEY_ESCAPE" or low == "q" or (self.view == "help" and ch == "?"):
                self.view = "main"
                self.scroll_offset = 0
                self._needs_full_clear = True
            elif name == "KEY_UP" or low == "k":
                self.scroll_offset = max(0, self.scroll_offset - 1)
            elif name == "KEY_DOWN" or low == "j":
                self.scroll_offset += 1
            elif name == "KEY_PGUP":
                self.scroll_offset = max(0, self.scroll_offset - 10)
            elif name == "KEY_PGDOWN":
                self.scroll_offset += 10
            elif name == "KEY_HOME" or ch == "g":
                self.scroll_offset = 0
            elif name == "KEY_END" or ch == "G":
                self.scroll_offset = 10**6
            elif name == "KEY_TAB" and self.view == "logs":
                self.logs_tab = "opencode" if self.logs_tab == "activity" else "activity"
                self.scroll_offset = 0
                self._needs_full_clear = True
            elif low == "r":
                self.action_refresh()
            return

        # Main view navigation
        if name == "KEY_RIGHT" or name == "KEY_TAB":
            self.selected_action = (self.selected_action + 1) % len(QUICK_ACTIONS)
            return
        if name == "KEY_LEFT" or name == "KEY_BTAB":
            self.selected_action = (self.selected_action - 1) % len(QUICK_ACTIONS)
            return
        if name == "KEY_ENTER" or ch in ("\r", "\n"):
            action = QUICK_ACTIONS[self.selected_action]
            getattr(self, action.handler_name)()
            return
        if name == "KEY_ESCAPE" or low == "q":
            self.running = False
            return

        # Direct hotkeys
        dispatch: Dict[str, Callable[[], None]] = {
            "h": self.action_hop,
            "d": self.action_doctor,
            "t": self.action_toggle,
            "c": self.action_connect,
            "s": self.action_disconnect,
            "f": self.action_fix_proxy,
            "1": self.action_start_services,
            "0": self.action_stop_services,
            "r": self.action_refresh,
            "l": self.action_open_logs,
            "o": self.action_open_output,
            "?": self.action_open_help,
        }
        if ch in ("?", "0", "1"):
            dispatch[ch]()
            return
        if low in dispatch:
            dispatch[low]()
            return
        if low == "p":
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
        """Consume the rest of a CSI sequence after blessed returns '\\x1b['."""
        if self.term is None:
            return None
        buf: List[str] = []
        for _ in range(32):
            nxt = self.term.inkey(timeout=0.05, esc_delay=0.01)
            if not nxt:
                return None
            s = str(nxt)
            if s == "M" and not buf:
                # Legacy X10/normal mouse: 3 raw bytes follow
                raw: List[str] = []
                for _ in range(3):
                    bch = self.term.inkey(timeout=0.05, esc_delay=0.01)
                    if not bch:
                        return None
                    raw.append(str(bch))
                cb, cx, cy = (ord(raw[0][0]) - 32, ord(raw[1][0]) - 32, ord(raw[2][0]) - 32)
                if cb == 64:
                    return MouseEvent(64, cx, cy, True)
                if cb == 65:
                    return MouseEvent(65, cx, cy, True)
                if cb == 3:
                    return MouseEvent(0, cx, cy, False)
                return MouseEvent(cb & 3, cx, cy, True)
            buf.append(s)
            if len(s) == 1 and (s.isalpha() or s == "~"):
                break
        seq = "".join(buf)
        m = SGR_MOUSE_RE.match(seq)
        if not m:
            return None
        return MouseEvent(
            button=int(m.group(1)),
            col=int(m.group(2)),
            row=int(m.group(3)),
            pressed=(m.group(4) == "M"),
        )

    def handle_mouse(self, ev: MouseEvent) -> None:
        if not ev.pressed:
            return

        # Scroll wheel (64 = up, 65 = down)
        if ev.button == 64:
            if self.view != "main":
                self.scroll_offset = max(0, self.scroll_offset - 3)
            else:
                self.activity_scroll = max(0, self.activity_scroll - 2)
            return
        if ev.button == 65:
            if self.view != "main":
                self.scroll_offset += 3
            else:
                self.activity_scroll += 2
            return

        # Right-click closes sub-views or cancels confirmation
        if ev.button == 2:
            if self.pending_confirm is not None:
                self.pending_confirm = None
                self.set_status("Cancelled", "info", 2.0)
            elif self.view != "main":
                self.view = "main"
                self.scroll_offset = 0
                self._needs_full_clear = True
            return

        # Left-click hit-testing (check latest/most specific hitboxes first)
        if ev.button != 0:
            return
        target: Optional[str] = None
        for box in reversed(self.hit_boxes):
            if box.row == ev.row and box.col_start <= ev.col <= box.col_end:
                target = box.action
                break
        if not target:
            return

        # Confirmation banner takes precedence on click too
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
            state = "paused" if self.paused else "resumed"
            self.set_status(f"Auto-refresh {state}", "info", 3.0)
            self.add_activity("info", f"Auto-refresh {state}")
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
            if 0 <= idx < len(QUICK_ACTIONS):
                self.selected_action = idx
                getattr(self, QUICK_ACTIONS[idx].handler_name)()

    def run(self) -> int:
        if self.term is None:
            print("Error: 'blessed' is required for interactive mode.", file=sys.stderr)
            print("Install it with: pip install blessed  (or apt install python3-blessed)", file=sys.stderr)
            print("Tip: run with --once for a non-interactive status snapshot.", file=sys.stderr)
            return 1

        # Initial fast refresh before entering interactive loop
        self.start_background_refresh(force_egress=True)

        with self.term.fullscreen(), self.term.cbreak(), self.term.hidden_cursor():
            # Enable SGR extended mouse clicks + scroll wheel reporting
            sys.stdout.write("\x1b[?1000h\x1b[?1006h")
            sys.stdout.flush()
            try:
                self.draw()
                while self.running:
                    now = time.monotonic()
                    if not self.paused and (now - self.last_refresh_at) >= self.refresh_interval:
                        self.start_background_refresh(force_egress=False)

                    # Short poll while busy/refreshing for smooth spinner animation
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
                sys.stdout.write("\x1b[?1006l\x1b[?1000l")
                sys.stdout.flush()

        print(style("Dashboard closed.", "ok"))
        return 0


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="sethop-dash",
        description="Interactive terminal dashboard for sethop",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Print a single status snapshot and exit",
    )
    parser.add_argument(
        "--refresh",
        type=float,
        default=2.0,
        metavar="SEC",
        help="Auto-refresh interval in seconds (1-30, default: 2)",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colors",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    if args.no_color or os.environ.get("NO_COLOR") is not None:
        set_color_enabled(False)
    elif not sys.stdout.isatty() and args.once:
        set_color_enabled(False)

    dash = Dashboard(refresh_interval=args.refresh)
    if args.once:
        print(dash.render_once())
        return 0
    return dash.run()


if __name__ == "__main__":
    raise SystemExit(main())
