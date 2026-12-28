"""Keymap validation, clipboard copy (argv-safe + OSC 52), and SGR mouse parsing."""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
import sys
from typing import Dict, List, Mapping, Optional, Tuple

from ..config import DEFAULT_KEYMAP
from .widgets import MouseEvent

SGR_MOUSE_RE = re.compile(r"^<(\d+);(\d+);(\d+)([Mm])$")


def build_keymap(overrides: Optional[Mapping[str, str]] = None) -> Tuple[Dict[str, str], List[str]]:
    """Merge keybinding overrides onto DEFAULT_KEYMAP and flag collisions."""
    effective = dict(DEFAULT_KEYMAP)
    warnings: List[str] = []
    if overrides:
        for action, key in overrides.items():
            if action not in DEFAULT_KEYMAP:
                warnings.append(f"unknown key action {action!r}")
                continue
            if not isinstance(key, str) or not key:
                warnings.append(f"invalid key for {action!r}: {key!r}")
                continue
            effective[action] = key

    seen: Dict[str, str] = {}
    for action, key in list(effective.items()):
        if key in seen:
            warnings.append(f"key {key!r} collides between {seen[key]!r} and {action!r}; reverting {action!r}")
            default_key = DEFAULT_KEYMAP[action]
            if default_key not in seen:
                effective[action] = default_key
                seen[default_key] = action
        else:
            seen[key] = action
    return effective, warnings


def reverse_keymap(keymap: Mapping[str, str]) -> Dict[str, str]:
    """Map pressed key character -> action name."""
    return {k: action for action, k in keymap.items()}


def parse_sgr_mouse(seq: str) -> Optional[MouseEvent]:
    m = SGR_MOUSE_RE.match(seq)
    if not m:
        return None
    return MouseEvent(
        button=int(m.group(1)),
        col=int(m.group(2)),
        row=int(m.group(3)),
        pressed=(m.group(4) == "M"),
    )


def copy_to_clipboard(
    text: str,
    *,
    platform: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    stream=None,
    popen_fn=subprocess.run,
) -> Tuple[bool, str]:
    """Copy text to the clipboard without shell interpolation (with OSC 52 fallback)."""
    plat = platform or ("windows" if sys.platform == "win32" else ("macos" if sys.platform == "darwin" else "linux"))
    env_map = os.environ if env is None else env
    search_path = env_map.get("PATH")

    candidates: List[List[str]] = []
    if plat == "macos":
        candidates.append(["pbcopy"])
    elif plat == "windows":
        candidates.append(["clip.exe"])
    else:
        if env_map.get("WAYLAND_DISPLAY"):
            candidates.append(["wl-copy"])
        candidates.extend([["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]])

    for argv in candidates:
        bin_path = shutil.which(argv[0], path=search_path)
        if not bin_path:
            continue
        try:
            proc = popen_fn(
                [bin_path, *argv[1:]],
                input=text.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
            )
            rc = getattr(proc, "returncode", 0)
            if rc == 0:
                return True, f"copied via {argv[0]}"
        except (OSError, subprocess.SubprocessError):
            continue

    # OSC 52 fallback (works over SSH / modern terminals).
    out_stream = stream if stream is not None else sys.stdout
    try:
        encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
        out_stream.write(f"\x1b]52;c;{encoded}\x07")
        out_stream.flush()
        return True, "copied via OSC 52"
    except Exception as exc:
        return False, f"clipboard copy failed: {exc}"


__all__ = [
    "SGR_MOUSE_RE",
    "build_keymap",
    "copy_to_clipboard",
    "parse_sgr_mouse",
    "reverse_keymap",
]
