#!/usr/bin/env bash
# sethop uninstaller for Linux and macOS
#
# Removes sethop/openhop files, stops services, restores the original
# opencode entry point from its verified backup, and removes the sudoers rule
# only when it belongs to sethop.
#
# Usage:
#   ./installers/uninstall.sh [--dry-run] [--yes] [--keep-config] [--purge]

set -euo pipefail

SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

SHARE_DIR="${SETHOP_SHARE_DIR:-$HOME/.local/share/sethop}"

if [ -f "$SHARE_DIR/sethop/__main__.py" ]; then
    PYTHONPATH="$SHARE_DIR${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m sethop uninstall "$@"
fi

if command -v sethop >/dev/null 2>&1; then
    exec sethop uninstall "$@"
fi

if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/../sethop/__main__.py" ]; then
    PYTHONPATH="$SCRIPT_DIR/..${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m sethop uninstall "$@"
fi

echo "sethop package not found — nothing to uninstall (or reinstall first)" >&2
exit 1
