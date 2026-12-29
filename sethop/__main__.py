from __future__ import annotations

import signal
import sys

from .cli import main

if __name__ == "__main__":
    if hasattr(signal, "SIGPIPE"):
        try:
            signal.signal(signal.SIGPIPE, signal.SIG_IGN)
        except (OSError, ValueError):
            pass
    sys.exit(main())
