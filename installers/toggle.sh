#!/usr/bin/env bash
# sethop mode toggle for Linux and macOS
#
# Thin wrapper around the shared Python core (`python3 -m sethop toggle`).
#
# Usage:
#   ./installers/toggle.sh unlimited
#   ./installers/toggle.sh account
#   ./installers/toggle.sh status

set -euo pipefail

usage() {
    echo "Usage: $0 <unlimited|account|status>"
}

if [ "$#" -ne 1 ]; then
    usage >&2
    exit 1
fi

case "$1" in
    unlimited|account|status) ;;
    -h|--help)
        usage
        exit 0
        ;;
    *)
        echo "Invalid mode: $1 (use 'unlimited', 'account', or 'status')" >&2
        exit 1
        ;;
esac

SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

SHARE_DIR="${SETHOP_SHARE_DIR:-$HOME/.local/share/sethop}"

if [ -f "$SHARE_DIR/sethop/__main__.py" ]; then
    PYTHONPATH="$SHARE_DIR${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m sethop toggle "$1"
fi

if command -v sethop >/dev/null 2>&1; then
    exec sethop toggle "$1"
fi

if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/../sethop/__main__.py" ]; then
    PYTHONPATH="$SCRIPT_DIR/..${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m sethop toggle "$1"
fi

echo "sethop package not found — run installers/install.sh first" >&2
exit 1
