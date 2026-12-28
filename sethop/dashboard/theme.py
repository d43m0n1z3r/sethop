"""Color themes, NO_COLOR handling, and Windows VT console detection."""

from __future__ import annotations

import os
import sys
from typing import Dict

THEMES: Dict[str, Dict[str, str]] = {
    "dark": {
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
    },
    "light": {
        "fg": "\033[38;5;236m",
        "fg_bright": "\033[38;5;16m",
        "fg_sec": "\033[38;5;242m",
        "fg_muted": "\033[38;5;245m",
        "border": "\033[38;5;250m",
        "border_focus": "\033[38;5;25m",
        "accent": "\033[38;5;25m",
        "accent_sel": "\033[48;5;25;38;5;255m",
        "ok": "\033[38;5;28m",
        "warn": "\033[38;5;166m",
        "err": "\033[38;5;160m",
        "bold": "\033[1m",
        "reset": "\033[0m",
    },
    "high-contrast": {
        "fg": "\033[38;5;255m",
        "fg_bright": "\033[1;38;5;231m",
        "fg_sec": "\033[38;5;253m",
        "fg_muted": "\033[38;5;250m",
        "border": "\033[38;5;255m",
        "border_focus": "\033[1;38;5;51m",
        "accent": "\033[1;38;5;51m",
        "accent_sel": "\033[48;5;51;38;5;16m",
        "ok": "\033[1;38;5;46m",
        "warn": "\033[1;38;5;226m",
        "err": "\033[1;38;5;196m",
        "bold": "\033[1m",
        "reset": "\033[0m",
    },
    "mono": {
        "fg": "",
        "fg_bright": "\033[1m",
        "fg_sec": "",
        "fg_muted": "\033[2m",
        "border": "",
        "border_focus": "\033[1m",
        "accent": "\033[1m",
        "accent_sel": "\033[7m",
        "ok": "\033[1m",
        "warn": "\033[4m",
        "err": "\033[1;4m",
        "bold": "\033[1m",
        "reset": "\033[0m",
    },
}

THEME_NAMES = tuple(THEMES.keys())
PALETTE: Dict[str, str] = dict(THEMES["dark"])
ACTIVE_THEME = "dark"
USE_COLOR = True


def set_theme(name: str) -> str:
    global ACTIVE_THEME, PALETTE
    key = name.strip().lower()
    if key not in THEMES:
        key = "dark"
    ACTIVE_THEME = key
    PALETTE.clear()
    PALETTE.update(THEMES[key])
    return ACTIVE_THEME


def set_color_enabled(enabled: bool) -> None:
    global USE_COLOR
    USE_COLOR = bool(enabled)


def supports_color(no_color_flag: bool = False) -> bool:
    if no_color_flag:
        return False
    if os.environ.get("NO_COLOR") is not None:
        return False
    return True


def enable_windows_vt() -> bool:
    """Enable ENABLE_VIRTUAL_TERMINAL_PROCESSING on legacy Windows consoles.

    Returns True if ANSI VT sequences are supported (always True on POSIX).
    """
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_ulong()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        enable_vt = 0x0004
        if mode.value & enable_vt:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | enable_vt))
    except Exception:
        return False


def style(text: str, *names: str) -> str:
    if not USE_COLOR or not text:
        return text
    prefix = "".join(PALETTE.get(name, "") for name in names)
    if not prefix:
        return text
    return f"{prefix}{text}{PALETTE['reset']}"


__all__ = [
    "ACTIVE_THEME",
    "PALETTE",
    "THEMES",
    "THEME_NAMES",
    "USE_COLOR",
    "enable_windows_vt",
    "set_color_enabled",
    "set_theme",
    "style",
    "supports_color",
]
