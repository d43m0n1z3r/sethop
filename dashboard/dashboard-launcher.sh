#!/bin/bash
# sethop Dashboard Launcher
# Prefers local repository dashboard.py when launched from a checkout,
# otherwise falls back to installed `sethop dash` or `sethop-dash`.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -f "$SCRIPT_DIR/dashboard.py" ]; then
    exec python3 "$SCRIPT_DIR/dashboard.py" "$@"
elif [ -x "$HOME/.local/bin/sethop" ]; then
    exec "$HOME/.local/bin/sethop" dash "$@"
elif command -v sethop >/dev/null 2>&1; then
    exec sethop dash "$@"
elif [ -x "$HOME/.local/bin/sethop-dash" ]; then
    exec "$HOME/.local/bin/sethop-dash" "$@"
elif command -v sethop-dash >/dev/null 2>&1; then
    exec sethop-dash "$@"
elif [ -f "$HOME/.local/share/sethop/dashboard.py" ]; then
    exec python3 "$HOME/.local/share/sethop/dashboard.py" "$@"
elif [ -f "$HOME/.local/share/opencode-unlimited/dashboard.py" ]; then
    exec python3 "$HOME/.local/share/opencode-unlimited/dashboard.py" "$@"
else
    echo "sethop not found. Please run installers/install.sh first." >&2
    exit 1
fi
