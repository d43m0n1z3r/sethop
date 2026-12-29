#!/usr/bin/env python3
"""Compatibility entry point for sethop dash / sethop-dash (delegates to sethop.dashboard.app)."""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
for _cand in (_SCRIPT_DIR, _SCRIPT_DIR.parent):
    if (_cand / "sethop" / "__init__.py").is_file() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))
        break

from sethop.dashboard.app import Dashboard, main, parse_args  # noqa: E402

__all__ = ["Dashboard", "main", "parse_args"]

if __name__ == "__main__":
    raise SystemExit(main())
