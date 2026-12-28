"""ANSI-aware text measurement, wrapping, boxes, and layout widgets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from . import theme

try:
    from wcwidth import wcwidth as _wcwidth  # type: ignore
except ImportError:
    _wcwidth = None  # type: ignore

ANSI_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")
ANSI_TOKEN_RE = re.compile(r"(\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~]))")

SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


@dataclass
class HitBox:
    row: int
    col_start: int
    col_end: int
    action: str


@dataclass
class MouseEvent:
    button: int
    col: int
    row: int
    pressed: bool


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
    return sum(char_width(ch) for ch in strip_ansi(text))


def truncate_ansi(text: str, max_width: int, ellipsis: str = "…") -> str:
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
    if saw_ansi and theme.USE_COLOR:
        out.append(theme.PALETTE["reset"])
    return "".join(out)


def pad_ansi(text: str, width: int, align: str = "left") -> str:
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
    if width <= 4:
        return [text]
    result: List[str] = []
    for raw in text.splitlines() or [""]:
        line = raw.expandtabs(4)
        if not line:
            result.append("")
            continue
        while visible_len(line) > width:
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
    width = max(12, width)
    inner = width - 4
    bcolor = "border_focus" if focused else "border"
    st = theme.style

    title_str = truncate_ansi(title, max(4, inner - 2))
    title_seg = f" {st(title_str, 'fg_bright', 'bold')} "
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
    top = st("╭─", bcolor) + title_seg + st("─" * dash_total, bcolor) + meta_seg + st("╮", bcolor)
    if visible_len(top) < width:
        top = (
            st("╭─", bcolor)
            + title_seg
            + st("─" * (dash_total + (width - visible_len(top))), bcolor)
            + meta_seg
            + st("╮", bcolor)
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
        out.append(st("│", bcolor) + " " + pad_ansi(line, inner) + " " + st("│", bcolor))
    out.append(st("╰" + ("─" * (width - 2)) + "╯", bcolor))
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


def short_path(path: Optional[Path], home: Optional[Path] = None) -> str:
    if path is None:
        return "not found"
    try:
        h = str(home if home is not None else Path.home())
        s = str(path)
        if h and s.startswith(h):
            return "~" + s[len(h) :]
        return s
    except Exception:
        return str(path)


__all__ = [
    "ANSI_RE",
    "ANSI_TOKEN_RE",
    "HitBox",
    "MouseEvent",
    "SPINNER_FRAMES",
    "char_width",
    "format_duration",
    "join_columns",
    "make_box",
    "pad_ansi",
    "short_path",
    "strip_ansi",
    "truncate_ansi",
    "visible_len",
    "wrap_plain",
]
