#!/bin/bash
# openhop Dashboard Launcher
# Starts the interactive CLI dashboard

# Check if dashboard is installed system-wide
if [ -f "$HOME/.local/bin/opencode-dashboard" ]; then
    exec "$HOME/.local/bin/opencode-dashboard"
elif [ -f "$HOME/.local/share/opencode-unlimited/dashboard.py" ]; then
    python3 "$HOME/.local/share/opencode-unlimited/dashboard.py"
else
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    if [ -f "$SCRIPT_DIR/dashboard/dashboard.py" ]; then
        python3 "$SCRIPT_DIR/dashboard/dashboard.py"
    else
        echo "Dashboard not found. Please run installers/install.sh first."
        exit 1
    fi
fi
