"""Pure, blessed-free view renderers for sethop."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from ..collector import Snapshot
from ..config import DEFAULT_QUOTA_PATTERNS
from ..history import sparkline
from ..probes import ServiceInfo
from . import theme
from .widgets import (
    HitBox,
    SPINNER_FRAMES,
    format_duration,
    join_columns,
    make_box,
    pad_ansi,
    short_path,
    strip_ansi,
    truncate_ansi,
    visible_len,
    wrap_plain,
)

import re

QUOTA_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in DEFAULT_QUOTA_PATTERNS)

PANEL_ORDER = ("warp", "services", "telemetry", "activity")


@dataclass
class QuickAction:
    key: str
    label: str
    handler_name: str


@dataclass
class ActivityEntry:
    timestamp: str
    level: str
    message: str


@dataclass
class CommandOutput:
    title: str
    command: str
    returncode: Optional[int]
    output: str
    duration_s: float
    timestamp: str


@dataclass
class PasswordPromptState:
    """View-only state for the masked sudo password modal (never stores plaintext)."""

    title: str
    reason: str
    masked_len: int = 0
    error: str = ""
    attempts_left: int = 3


@dataclass
class RenderState:
    platform: str = "linux"
    mode: str = "unknown"
    mode_detail: str = ""
    proxy_port: int = 40000
    proxy_open: Optional[bool] = None
    warp_status: str = "unknown"
    warp_detail: str = ""
    warp_mode: str = ""
    warp_protocol: str = ""
    backend: str = "warp"
    rootless: bool = False
    pool_healthy: int = 0
    pool_total: int = 0
    desktop_installed: bool = False
    desktop_wrapped: bool = False
    desktop_commands: bool = False
    desktop_detail: str = ""
    egress_ip: str = ""
    egress_meta: str = ""
    egress_latency_ms: Optional[int] = None
    connected_since: Optional[float] = None
    services: List[ServiceInfo] = field(default_factory=list)
    rotation_count: int = 0
    guard_hops: Optional[int] = None
    guard_burnt_count: int = 0
    last_hop_ts: Optional[str] = None
    quota_hit_count: int = 0
    last_quota_hit: Optional[str] = None
    last_quota_ts: Optional[str] = None
    opencode_log_file: Optional[Path] = None
    log_tail_lines: List[str] = field(default_factory=list)
    activity: Sequence[ActivityEntry] = field(default_factory=list)
    last_command: Optional[CommandOutput] = None
    quick_actions: List[QuickAction] = field(default_factory=list)
    selected_action: int = 0
    focused_panel: str = "warp"
    view: str = "main"
    logs_tab: str = "activity"
    follow_tail: bool = True
    search_query: str = ""
    search_active: bool = False
    search_match_index: int = 0
    search_match_count: int = 0
    scroll_offset: int = 0
    activity_scroll: int = 0
    paused: bool = False
    refreshing: bool = False
    refresh_interval: float = 2.0
    last_refresh_at: float = 0.0
    last_refresh_duration_ms: int = 0
    spin_idx: int = 0
    busy_action: Optional[str] = None
    status_message: str = ""
    status_level: str = "info"
    status_until: float = 0.0
    pending_confirm_prompt: Optional[str] = None
    password_prompt: Optional[PasswordPromptState] = None
    snapshot_mode: bool = False
    read_only: bool = False
    stats: Dict[str, Any] = field(default_factory=dict)
    usage: Dict[str, Any] = field(default_factory=dict)
    diagnostics_data: Optional[Dict[str, Any]] = None
    paths_summary: List[Tuple[str, Optional[Path]]] = field(default_factory=list)
    keymap: Dict[str, str] = field(default_factory=dict)
    hit_boxes: List[HitBox] = field(default_factory=list)
    now_monotonic: Optional[float] = None
    now_clock_str: Optional[str] = None


def status_badge(state: str) -> Tuple[str, str]:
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


def _mode_tag(mode: str) -> str:
    st = theme.style
    if mode == "unlimited":
        return st("● unlimited", "ok")
    if mode == "account":
        return st("◐ account", "warn")
    if mode == "uninstalled":
        return st("○ uninstalled", "fg_muted")
    return st("? unknown", "fg_muted")


def render_header(s: RenderState, width: int) -> List[str]:
    st = theme.style
    now_str = s.now_clock_str or datetime.now().strftime("%H:%M:%S")
    now_mono = time.monotonic() if s.now_monotonic is None else s.now_monotonic
    ro_tag = f"  {st('[RO]', 'warn')}" if s.read_only else ""
    left = f"{st('sethop', 'fg_bright', 'bold')}  {_mode_tag(s.mode)}{ro_tag}  {st('·', 'fg_muted')}  {st(s.platform, 'fg_sec')}"

    if s.paused:
        refresh_tag = st("paused", "warn")
    elif s.snapshot_mode:
        refresh_tag = st("snapshot", "fg_muted")
    elif s.refreshing:
        frame = SPINNER_FRAMES[s.spin_idx % len(SPINNER_FRAMES)]
        refresh_tag = st(f"{frame} sync", "accent")
    else:
        rem = max(0, int(round(s.refresh_interval - (now_mono - s.last_refresh_at))))
        refresh_tag = st(f"{int(s.refresh_interval)}s", "fg_muted") if s.last_refresh_at == 0 else st(f"next {rem}s", "fg_muted")

    view_label = st(f"[{s.view}]", "accent") + "  " if s.view != "main" else ""
    right = f"{view_label}{refresh_tag}  {st(now_str, 'fg_sec')}"
    gap = width - visible_len(left) - visible_len(right)
    if gap < 2:
        line = pad_ansi(left, max(1, width - visible_len(right) - 2)) + "  " + right
    else:
        line = left + (" " * gap) + right

    right_start = width - visible_len(right) + 1
    if view_label:
        vl_w = visible_len(view_label)
        s.hit_boxes.append(HitBox(1, right_start, right_start + vl_w - 1, "back"))
        rt_start = right_start + vl_w
    else:
        rt_start = right_start
    rt_w = visible_len(refresh_tag)
    if rt_w > 0 and not s.snapshot_mode:
        s.hit_boxes.append(HitBox(1, rt_start, rt_start + rt_w - 1, "toggle_pause"))

    return [pad_ansi(line, width), st("─" * width, "border")]


def render_warp_panel(s: RenderState, width: int, height: int) -> List[str]:
    st = theme.style
    now_mono = time.monotonic() if s.now_monotonic is None else s.now_monotonic
    badge_text, badge_color = status_badge(s.warp_status)
    if s.warp_status == "connected" and s.egress_ip:
        ip_str = st(s.egress_ip, "accent", "bold")
        if s.egress_latency_ms is not None:
            ip_str += st(f"  {s.egress_latency_ms}ms", "fg_muted")
    elif s.warp_status == "connected":
        ip_str = st("probing…", "fg_muted")
    else:
        ip_str = st("—", "fg_muted")

    uptime_str = (
        st(format_duration(now_mono - s.connected_since), "fg")
        if s.connected_since is not None
        else st("—", "fg_muted")
    )

    if s.proxy_open is True:
        proxy_str = st(f"● :{s.proxy_port} listening", "ok")
    elif s.proxy_open is False:
        if s.mode == "unlimited" and s.warp_mode == "warp":
            proxy_str = st(f"✕ :{s.proxy_port} closed (mode=warp · [f] fix)", "err")
        elif s.mode == "unlimited" and s.warp_protocol == "wireguard":
            proxy_str = st(f"✕ :{s.proxy_port} closed (wireguard · [f] fix)", "err")
        else:
            proxy_str = st(f"○ :{s.proxy_port} closed", "fg_muted")
    else:
        proxy_str = st("—", "fg_muted")

    detail_str = s.egress_meta if (s.warp_status == "connected" and s.egress_meta) else (s.warp_detail or "—")
    inner = width - 4
    lbl_w = 9
    val_w = max(8, inner - lbl_w)

    def row(lbl: str, val: str) -> str:
        return pad_ansi(st(lbl, "fg_sec"), lbl_w) + truncate_ansi(val, val_w)

    body = [
        row("Status", st(badge_text, badge_color)),
        row("Detail", st(detail_str, "fg_muted")),
        row("Egress", ip_str),
        row("Uptime", uptime_str),
        row("Proxy", proxy_str),
    ]
    meta = st(f"{s.last_refresh_duration_ms}ms", "fg_muted") if s.last_refresh_at else ""
    if s.backend != "warp":
        title = f"{s.backend.upper()} link" + (" (rootless)" if s.rootless else "")
        if s.pool_total > 0:
            title += f" {s.pool_healthy}/{s.pool_total}"
    else:
        title = "WARP link"
    return make_box(title, body, width, right_meta=meta, focused=(s.focused_panel == "warp"), height=height)


def render_services_panel(s: RenderState, width: int, height: int) -> List[str]:
    st = theme.style
    inner = width - 4
    lbl_w = 11
    state_w = 15
    note_w = max(0, inner - lbl_w - state_w)

    body: List[str] = []
    if not s.services:
        body.append(st("No service status available", "fg_muted"))
    else:
        for svc in s.services:
            badge_text, badge_color = status_badge(svc.state)
            line = pad_ansi(st(svc.label, "fg"), lbl_w) + pad_ansi(st(badge_text, badge_color), state_w)
            if note_w >= 11 and svc.note:
                line += st(truncate_ansi(svc.note, note_w), "fg_muted")
            body.append(line)

    if body and (height is None or height >= 7):
        body.append("")
    mode_lbl = pad_ansi(st("Mode", "fg_sec"), lbl_w)
    mode_line = mode_lbl + pad_ansi(_mode_tag(s.mode), state_w)
    if note_w >= 11 and s.mode_detail:
        mode_line += st(truncate_ansi(s.mode_detail, note_w), "fg_muted")
    body.append(mode_line)

    if s.desktop_installed:
        if s.desktop_wrapped:
            desk_badge = st("● Routed", "ok")
        elif s.mode == "unlimited":
            desk_badge = st("◐ Unwrapped", "warn")
        else:
            desk_badge = st("○ Direct", "fg_sec")
        desk_line = pad_ansi(st("Desktop", "fg_sec"), lbl_w) + pad_ansi(desk_badge, state_w)
        if note_w >= 11 and s.desktop_commands:
            desk_line += st(truncate_ansi("slash cmds", note_w), "fg_muted")
        body.append(desk_line)

    active_n = sum(1 for svc in s.services if svc.state == "active")
    meta = st(f"{active_n}/{len(s.services)} up", "fg_muted") if s.services else ""
    return make_box("Services", body, width, right_meta=meta, focused=(s.focused_panel == "services"), height=height)


def render_telemetry_panel(s: RenderState, width: int) -> List[str]:
    st = theme.style
    inner = width - 4
    col_w = max(12, inner // 3)
    rot_total = max(s.rotation_count, s.guard_hops or 0)
    rot_str = f"{rot_total} ({s.guard_burnt_count} burnt)" if s.guard_burnt_count > 0 else str(rot_total)
    stats_line = (
        pad_ansi(st("Rotations ", "fg_sec") + st(rot_str, "fg_bright", "bold"), col_w)
        + pad_ansi(
            st("Quota hits ", "fg_sec") + st(str(s.quota_hit_count), "warn" if s.quota_hit_count > 0 else "fg_bright", "bold"),
            col_w,
        )
        + pad_ansi(
            st("Last hop ", "fg_sec") + st(s.last_hop_ts or "—", "fg" if s.last_hop_ts else "fg_muted"),
            max(8, inner - 2 * col_w),
        )
    )
    log_disp = short_path(s.opencode_log_file) if s.opencode_log_file else "no OpenCode log found"
    log_line = pad_ansi(st("Log", "fg_sec"), 11) + st(truncate_ansi(log_disp, max(8, inner - 11)), "fg_muted")
    if s.last_quota_hit:
        q_prefix = f"{s.last_quota_ts}  " if s.last_quota_ts else ""
        q_text = st(truncate_ansi(q_prefix + s.last_quota_hit, max(8, inner - 11)), "warn")
    else:
        q_text = st("No quota hits detected", "fg_muted")
    quota_line = pad_ansi(st("Last quota", "fg_sec"), 11) + q_text
    return make_box("Telemetry", [stats_line, log_line, quota_line], width, right_meta=st("[a] stats", "fg_muted"), focused=(s.focused_panel == "telemetry"))


def render_activity_panel(s: RenderState, width: int, max_rows: int = 5) -> List[str]:
    st = theme.style
    inner = width - 4
    all_entries = list(reversed(list(s.activity)))
    total = len(all_entries)
    max_scroll = max(0, total - max_rows)
    s.activity_scroll = max(0, min(s.activity_scroll, max_scroll))
    entries = all_entries[s.activity_scroll : s.activity_scroll + max_rows]
    body: List[str] = []
    level_colors = {"ok": "ok", "warn": "warn", "error": "err", "info": "fg_sec"}
    for entry in entries:
        c = level_colors.get(entry.level, "fg_sec")
        ts = st(entry.timestamp, "fg_muted")
        lvl = pad_ansi(st(entry.level, c), 6)
        msg = truncate_ansi(entry.message, max(8, inner - 17))
        body.append(f"{ts}  {lvl} {st(msg, 'fg')}")
    if not body:
        body.append(st("No events yet", "fg_muted"))
    if total > max_rows:
        pos = f"{s.activity_scroll + 1}-{min(total, s.activity_scroll + max_rows)}/{total}"
        meta = st(f"{pos} · [l] all", "fg_muted")
    else:
        meta = st("[l] all", "fg_muted")
    return make_box("Activity", body, width, right_meta=meta, focused=(s.focused_panel == "activity"), height=max_rows + 2)


def render_action_bar(s: RenderState, width: int) -> Tuple[List[str], List[Tuple[int, int, int, int]]]:
    st = theme.style
    tokens: List[Tuple[int, str]] = []
    for idx, action in enumerate(s.quick_actions):
        if idx == s.selected_action:
            tok = st(f" {action.key} {action.label} ", "accent_sel", "bold")
        else:
            tok = f"{st('[' + action.key + ']', 'accent')} {st(action.label, 'fg_sec')}"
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


def render_status_line(s: RenderState, width: int, status_row: int = 0) -> str:
    st = theme.style
    now_mono = time.monotonic() if s.now_monotonic is None else s.now_monotonic
    if s.pending_confirm_prompt is not None:
        prefix = st("Confirm: ", "warn", "bold") + st(s.pending_confirm_prompt, "fg_bright") + "  "
        yes_tok = st("[y] yes", "ok", "bold")
        mid_sep = "  "
        no_tok = st("[n / Esc] cancel", "fg_sec")
        if status_row > 0:
            yes_start = visible_len(prefix) + 1
            yes_end = yes_start + visible_len(yes_tok) - 1
            no_start = yes_end + 1 + len(mid_sep)
            no_end = no_start + visible_len(no_tok) - 1
            s.hit_boxes.append(HitBox(status_row, yes_start, yes_end, "confirm_yes"))
            s.hit_boxes.append(HitBox(status_row, no_start, no_end, "confirm_no"))
        return pad_ansi(prefix + yes_tok + mid_sep + no_tok, width)

    if s.busy_action:
        frame = SPINNER_FRAMES[s.spin_idx % len(SPINNER_FRAMES)]
        return pad_ansi(st(f"{frame} {s.busy_action}…", "accent"), width)

    if s.status_message and now_mono < s.status_until:
        c = {"ok": "ok", "warn": "warn", "error": "err", "info": "accent"}.get(s.status_level, "fg_sec")
        return pad_ansi(st(s.status_message, c), width)

    hint = "Click or Tab/←→ · [a] stats · [o] output · [y] copy · [p] pause · [q] quit"
    return pad_ansi(st(hint, "fg_muted"), width)


def render_scrollable_box(
    s: RenderState,
    title: str,
    raw_lines: List[str],
    width: int,
    body_height: int,
    right_meta: str = "",
    colorize_fn: Optional[Callable[[str], str]] = None,
) -> List[str]:
    total = len(raw_lines)
    max_scroll = max(0, total - body_height)
    s.scroll_offset = max(0, min(s.scroll_offset, max_scroll))
    visible = raw_lines[s.scroll_offset : s.scroll_offset + body_height]
    styled_lines = [colorize_fn(ln) if colorize_fn else ln for ln in visible]
    if not styled_lines:
        styled_lines = [theme.style("(empty)", "fg_muted")]
    pos_meta = f"{s.scroll_offset + 1}-{min(total, s.scroll_offset + body_height)}/{total}" if total else "0/0"
    meta = f"{right_meta} · {pos_meta}" if right_meta else pos_meta
    return make_box(title, styled_lines, width, right_meta=meta, height=body_height + 2)


def render_main_view(s: RenderState, width: int, height: int) -> List[str]:
    lines: List[str] = []
    lines.extend(render_header(s, width))
    two_col = width >= 72
    compact = height <= 25 or (not two_col and height <= 32)
    if not compact:
        lines.append("")

    panel_h = 7
    action_bar, action_spans = render_action_bar(s, width)
    footer_len = len(action_bar) + 2

    if two_col:
        gap = 2
        left_w = (width - gap) // 2
        right_w = width - gap - left_w
        lines.extend(
            join_columns(
                render_warp_panel(s, left_w, panel_h),
                render_services_panel(s, right_w, panel_h),
                left_w,
                right_w,
                gap=gap,
            )
        )
    else:
        svc_h = 6 if (len(action_bar) > 3 and height <= 27) else panel_h
        lines.extend(render_warp_panel(s, width, panel_h))
        if not compact:
            lines.append("")
        lines.extend(render_services_panel(s, width, svc_h))

    if not compact:
        lines.append("")
    tel_start_row = len(lines) + 1
    tel_box = render_telemetry_panel(s, width)
    lines.extend(tel_box)
    for r in range(tel_start_row, tel_start_row + len(tel_box)):
        s.hit_boxes.append(HitBox(r, 1, width, "open_opencode_logs"))

    spacer_before_activity = 0 if compact else 1
    spacer_before_footer = 0 if compact else 1
    avail_for_activity = height - len(lines) - footer_len - spacer_before_footer
    if avail_for_activity >= 4 + spacer_before_activity:
        max_rows = min(8, avail_for_activity - 2 - spacer_before_activity)
        if max_rows >= 2:
            if spacer_before_activity:
                lines.append("")
            act_start_row = len(lines) + 1
            act_box = render_activity_panel(s, width, max_rows=max_rows)
            lines.extend(act_box)
            for r in range(act_start_row, act_start_row + len(act_box)):
                s.hit_boxes.append(HitBox(r, 1, width, "open_activity_logs"))

    if spacer_before_footer:
        lines.append("")
    bar_start_row = len(lines) + 1
    for row_off, c_start, c_end, act_idx in action_spans:
        s.hit_boxes.append(HitBox(bar_start_row + row_off, c_start, c_end, f"action:{act_idx}"))
    lines.extend(action_bar)
    lines.append(theme.style("─" * width, "border"))
    lines.append(render_status_line(s, width, status_row=len(lines) + 1))
    return lines


def render_output_view(s: RenderState, width: int, height: int) -> List[str]:
    st = theme.style
    lines = render_header(s, width)
    lines.append("")
    res = s.last_command
    body_h = max(6, height - 9)
    if res is None:
        lines.extend(make_box("Command output", [st("No command has been run yet.", "fg_muted")], width, height=body_h + 2))
    else:
        rc_str = st("ok", "ok") if res.returncode == 0 else st(f"exit {res.returncode}", "err")
        header_meta = f"{res.timestamp} · {res.duration_s:.1f}s · {strip_ansi(rc_str)}"
        lines.append(pad_ansi(st("$ ", "accent") + st(res.command, "fg_sec"), width))
        wrapped = wrap_plain(strip_ansi(res.output), max(16, width - 6))
        lines.extend(render_scrollable_box(s, res.title, wrapped, width, body_h, right_meta=header_meta))

    lines.append("")
    lines.append(st("─" * width, "border"))
    s.hit_boxes.append(HitBox(len(lines) + 1, 1, width, "back"))
    lines.append(pad_ansi(st("Scroll · [↑↓/jk] · [PgUp/Dn] · [y] copy · [Esc/q] back", "fg_muted"), width))
    return lines


def filter_log_lines(lines: Sequence[str], query: str) -> Tuple[List[str], List[int]]:
    """Return (lines, matching_indices) for case-insensitive substring search."""
    if not query:
        return list(lines), []
    q = query.lower()
    matches = [idx for idx, ln in enumerate(lines) if q in ln.lower()]
    return list(lines), matches


def render_logs_view(s: RenderState, width: int, height: int) -> List[str]:
    st = theme.style
    lines = render_header(s, width)
    lines.append("")

    tab_act = st(" Activity ", "accent_sel", "bold") if s.logs_tab == "activity" else st(" Activity ", "fg_sec")
    tab_oc = st(" OpenCode log ", "accent_sel", "bold") if s.logs_tab == "opencode" else st(" OpenCode log ", "fg_sec")
    follow_tag = st("follow:on", "ok") if s.follow_tail else st("follow:off", "warn")
    tab_row = len(lines) + 1
    act_w = visible_len(tab_act)
    oc_start = act_w + 3
    oc_w = visible_len(tab_oc)
    s.hit_boxes.append(HitBox(tab_row, 1, act_w, "tab:activity"))
    s.hit_boxes.append(HitBox(tab_row, oc_start, oc_start + oc_w - 1, "tab:opencode"))
    lines.append(pad_ansi(f"{tab_act}  {tab_oc}   {follow_tag}  {st('[Tab] switch · [F] follow', 'fg_muted')}", width))

    body_h = max(6, height - 9)
    q = s.search_query
    if s.logs_tab == "activity":
        raw = [f"{e.timestamp}  {e.level:<5}  {e.message}" for e in reversed(list(s.activity))]
        _, matches = filter_log_lines(raw, q)
        s.search_match_count = len(matches)
        if q and s.search_active:
            raw = [raw[i] for i in matches]

        def color_activity(ln: str) -> str:
            parts = ln.split("  ", 2)
            if len(parts) == 3:
                ts, lvl, msg = parts
                lc = {"ok": "ok", "warn": "warn", "error": "err"}.get(lvl.strip(), "fg_sec")
                if q and q.lower() in ln.lower():
                    return st(f"{ts}  {lvl}  {msg}", "accent", "bold")
                return f"{st(ts, 'fg_muted')}  {st(lvl, lc)}  {st(msg, 'fg')}"
            return st(ln, "fg")

        meta = f"/{q} ({s.search_match_count})" if q else ""
        lines.extend(render_scrollable_box(s, "Activity log", raw, width, body_h, right_meta=meta, colorize_fn=color_activity))
    else:
        wrapped: List[str] = []
        for raw_ln in s.log_tail_lines:
            wrapped.extend(wrap_plain(raw_ln, max(16, width - 6)))
        _, matches = filter_log_lines(wrapped, q)
        s.search_match_count = len(matches)
        if s.follow_tail and not q:
            s.scroll_offset = max(0, len(wrapped) - body_h)
        file_meta = short_path(s.opencode_log_file) if s.opencode_log_file else "no file"
        meta = f"{file_meta} · /{q} ({s.search_match_count})" if q else file_meta

        def color_oc(ln: str) -> str:
            if q and q.lower() in ln.lower():
                return st(ln, "accent", "bold")
            if any(pat.search(ln) for pat in QUOTA_PATTERNS):
                return st(ln, "warn")
            if "error" in ln.lower():
                return st(ln, "err")
            return st(ln, "fg_sec")

        lines.extend(render_scrollable_box(s, "OpenCode log", wrapped, width, body_h, right_meta=meta, colorize_fn=color_oc))

    lines.append("")
    lines.append(st("─" * width, "border"))
    if s.search_active:
        footer = f"Search: /{s.search_query}_  ({s.search_match_count} matches · Enter done · Esc clear)"
    else:
        footer = "[/] search · [n/N] next/prev · [F] follow · [y] copy · [Tab] tab · [Esc/q] back"
    s.hit_boxes.append(HitBox(len(lines) + 1, 1, width, "back"))
    lines.append(pad_ansi(st(footer, "fg_muted"), width))
    return lines


def render_analytics_view(s: RenderState, width: int, height: int) -> List[str]:
    st = theme.style
    lines = render_header(s, width)
    lines.append("")
    body_h = max(8, height - 8)
    stats = s.stats or {}
    hops = stats.get("hops", {})
    qh = stats.get("quota_hits", {})
    bb = stats.get("burnt_blocks", {})
    rc = stats.get("reset_countdown", {})
    per_hour = qh.get("per_hour_24h") or []
    spark = sparkline(per_hour) if per_hour else "—"

    body = [
        st("Hops", "fg_bright", "bold"),
        f"  Total {hops.get('total', 0)} · ok {hops.get('succeeded', 0)} · failed {hops.get('failed', 0)} · rate {hops.get('success_rate_pct') if hops.get('success_rate_pct') is not None else '—'}%",
        f"  Duration median {hops.get('duration_median_s') if hops.get('duration_median_s') is not None else '—'}s · p95 {hops.get('duration_p95_s') if hops.get('duration_p95_s') is not None else '—'}s",
        "",
        st("Quota hits", "fg_bright", "bold"),
        f"  Total {qh.get('total', 0)} · last 24h {qh.get('last_24h', 0)} · trend {qh.get('trend', 'steady')}",
        f"  24h sparkline: {st(spark, 'accent')}",
        f"  Next reset (UTC): {rc.get('formatted', '—')} ({rc.get('next_reset_utc', '—')})",
        "",
        st("Burnt blocks", "fg_bright", "bold"),
        f"  Current {bb.get('current', 0)} · peak {bb.get('peak', 0)} · delta 24h {bb.get('delta_24h', 0):+d}",
    ]
    usage = s.usage or {}
    if usage:
        oc = usage.get("opencode") or {}
        win = oc.get("window") or {}
        today = oc.get("today") or {}
        rt = usage.get("routing") or {}
        eff = usage.get("efficiency") or {}
        body.extend([
            "",
            st(f"Usage ({usage.get('days', 7)}d / today)", "fg_bright", "bold"),
            f"  Tokens: {int(win.get('tokens_total', 0) or 0):,} total (today {int(today.get('tokens_total', 0) or 0):,})",
            f"  Breakdown: in {int(win.get('tokens_input', 0) or 0):,} · out {int(win.get('tokens_output', 0) or 0):,} · reason {int(win.get('tokens_reasoning', 0) or 0):,} · cache {int(win.get('tokens_cache_read', 0) or 0):,}",
            f"  Activity: {int(win.get('sessions', 0) or 0)} sessions · {int(win.get('messages', 0) or 0)} msgs · ${float(win.get('cost_usd', 0.0) or 0.0):.4f}",
            f"  Routing: {int(rt.get('unique_egress_ips', 0) or 0)} unique IPs · {int(rt.get('unique_prefixes', 0) or 0)} /64s"
            + (f" · {int(eff['tokens_per_hop']):,} tok/hop" if eff.get("tokens_per_hop") is not None else ""),
        ])
        models = oc.get("models") or []
        if models:
            top_txt = " · ".join(f"{m['model']} ({int(m.get('tokens_total', 0) or 0):,})" for m in models[:3])
            body.append(f"  Models: {top_txt}")
    lines.extend(render_scrollable_box(s, "Analytics & trends", body, width, body_h))
    lines.append("")
    lines.append(st("─" * width, "border"))
    s.hit_boxes.append(HitBox(len(lines) + 1, 1, width, "back"))
    lines.append(pad_ansi(st("Scroll · [↑↓/jk] · [r] refresh · [Esc/q] back", "fg_muted"), width))
    return lines


def render_diagnostics_view(s: RenderState, width: int, height: int) -> List[str]:
    st = theme.style
    lines = render_header(s, width)
    lines.append("")
    body_h = max(8, height - 8)
    diag = s.diagnostics_data
    if not diag:
        body = [st("Running read-only diagnostics (firewall, leak, TLS, endpoints)…", "fg_muted")]
        meta = ""
    else:
        overall = str(diag.get("overall", "unknown"))
        ov_color = {"ok": "ok", "warn": "warn", "fail": "err"}.get(overall, "fg_muted")
        meta = f"{overall}"
        body = [st(f"Overall: {overall.upper()}", ov_color, "bold"), ""]
        for check in diag.get("checks", []):
            if not isinstance(check, dict):
                continue
            status = str(check.get("status", "unknown"))
            icon, color = {
                "ok": ("●", "ok"),
                "warn": ("◐", "warn"),
                "fail": ("✕", "err"),
                "skip": ("–", "fg_muted"),
            }.get(status, ("?", "fg_muted"))
            lat = f" ({check['latency_ms']}ms)" if check.get("latency_ms") is not None else ""
            header = f"{st(icon, color)} {pad_ansi(st(str(check.get('name', '')), 'fg_bright', 'bold'), 19)} {st(status + lat, color)}"
            body.append(header)
            detail = str(check.get("detail", ""))
            if detail:
                for wl in wrap_plain(detail, max(16, width - 8)):
                    body.append("    " + st(wl, "fg_sec"))
            hint = str(check.get("hint", ""))
            if hint:
                for wl in wrap_plain(f"hint: {hint}", max(16, width - 8)):
                    body.append("    " + st(wl, "fg_muted"))
            data = check.get("data") if isinstance(check.get("data"), dict) else {}
            if data.get("apply_command"):
                body.append("    " + st(f"manual: {data['apply_command']}", "accent"))
            body.append("")
    lines.extend(render_scrollable_box(s, "Deep diagnostics", body, width, body_h, right_meta=meta))
    lines.append("")
    lines.append(st("─" * width, "border"))
    s.hit_boxes.append(HitBox(len(lines) + 1, 1, width, "back"))
    lines.append(pad_ansi(st("Scroll · [r] re-run · [y] copy · [E] export report · [Esc/q] back", "fg_muted"), width))
    return lines


def render_help_view(s: RenderState, width: int, height: int) -> List[str]:
    st = theme.style
    lines = render_header(s, width)
    lines.append("")
    km = s.keymap
    controls = [
        (km.get("hop", "h"), "Hop — verified IP rotation with burnt-prefix retry"),
        (km.get("doctor", "d"), "Doctor — run upstream openhop health script"),
        (km.get("diagnostics", "D"), "Diagnostics — firewall, leak, TLS & endpoint checks"),
        (km.get("report", "E"), "Export redacted diagnostics bundle (.zip)"),
        (km.get("toggle", "t"), "Toggle — switch between unlimited and account mode"),
        (f"{km.get('connect', 'c')} / {km.get('disconnect', 's')}", "Connect / disconnect Cloudflare WARP"),
        (km.get("fix_proxy", "f"), "Fix proxy — stop taskbar & switch WARP to MASQUE :40000"),
        (f"{km.get('start_services', '1')} / {km.get('stop_services', '0')}", "Start / stop openhop background services"),
        (km.get("refresh", "r"), "Refresh all status checks and egress IP"),
        (km.get("pause", "p"), "Pause / resume auto-refresh timer"),
        (km.get("logs", "l"), "Open Activity & OpenCode logs (/ search, F follow)"),
        (km.get("analytics", "a"), "Open analytics view (sparklines, trends, reset)"),
        (km.get("output", "o"), "View output from the last command"),
        (km.get("copy", "y"), "Copy egress IP / endpoint cmd / output to clipboard"),
        ("Tab / [ ]", "Cycle action focus / panel focus border"),
        ("? / Esc / q", "Toggle help / close overlay / quit"),
    ]
    ctrl_lines = [f"{pad_ansi(st(k, 'accent'), 12)} {st(desc, 'fg')}" for k, desc in controls]
    diag_lines = []
    for label, path in s.paths_summary:
        exists = path is not None and path.exists()
        dot = st("●", "ok") if exists else st("○", "fg_muted")
        txt = short_path(path) if exists else "missing"
        diag_lines.append(f"{dot} {pad_ansi(st(label, 'fg'), 12)} {st(txt, 'fg_sec' if exists else 'fg_muted')}")
    raw_lines = [st("Controls", "fg_bright", "bold")] + ctrl_lines + ["", st("Environment paths", "fg_bright", "bold")] + diag_lines
    body_h = max(8, height - 8)
    lines.extend(render_scrollable_box(s, "Help & diagnostics", raw_lines, width, body_h))
    lines.append("")
    lines.append(st("─" * width, "border"))
    s.hit_boxes.append(HitBox(len(lines) + 1, 1, width, "back"))
    lines.append(pad_ansi(st("Scroll · [↑↓/jk] · [Esc/q/?/click here] back", "fg_muted"), width))
    return lines


def overlay_password_popup(
    base_lines: List[str],
    prompt: PasswordPromptState,
    width: int,
    height: int,
) -> List[str]:
    """Overlay a centered, masked sudo password modal on top of base_lines."""
    st = theme.style
    modal_w = max(36, min(60, width - 4))
    inner_w = modal_w - 4

    field_inner = max(12, inner_w - 4)
    dots = "•" * prompt.masked_len
    if len(dots) > field_inner - 1:
        dots = dots[-(field_inner - 1) :]
    input_content = st(dots, "fg_bright", "bold") + st("▌", "accent")
    input_line = st("[", "border_focus") + " " + pad_ansi(input_content, field_inner) + " " + st("]", "border_focus")

    body: List[str] = [
        st(truncate_ansi(prompt.reason, inner_w), "fg_sec"),
        "",
        input_line,
    ]
    if prompt.error:
        body.append(st(truncate_ansi(prompt.error, inner_w), "err"))
    else:
        body.append(st("Input is hidden and never saved", "fg_muted"))
    body.append(st("[Enter] submit · [Esc] cancel", "fg_muted"))

    modal = make_box(
        prompt.title or "Password required",
        body,
        modal_w,
        right_meta=st(f"{prompt.attempts_left} left", "fg_muted") if prompt.attempts_left < 3 else "",
        focused=True,
    )

    out = list(base_lines)
    while len(out) < height:
        out.append(" " * width)

    top_row = max(1, (height - len(modal)) // 2)
    left_col = max(0, (width - modal_w) // 2)
    right_w = max(0, width - left_col - modal_w)

    for idx, m_line in enumerate(modal):
        row = top_row + idx
        if row >= len(out):
            break
        plain = strip_ansi(out[row])
        left_pad = plain[:left_col].ljust(left_col)
        right_pad = plain[left_col + modal_w : width].ljust(right_w) if right_w > 0 else ""
        # Dim background around modal safely using plain text so ANSI escapes never tear.
        out[row] = st(left_pad, "fg_muted") + m_line + st(right_pad, "fg_muted")
    return out


__all__ = [
    "ActivityEntry",
    "CommandOutput",
    "PANEL_ORDER",
    "PasswordPromptState",
    "QUOTA_PATTERNS",
    "QuickAction",
    "RenderState",
    "filter_log_lines",
    "overlay_password_popup",
    "render_action_bar",
    "render_activity_panel",
    "render_analytics_view",
    "render_diagnostics_view",
    "render_header",
    "render_help_view",
    "render_logs_view",
    "render_main_view",
    "render_output_view",
    "render_scrollable_box",
    "render_services_panel",
    "render_status_line",
    "render_telemetry_panel",
    "render_warp_panel",
    "status_badge",
]
