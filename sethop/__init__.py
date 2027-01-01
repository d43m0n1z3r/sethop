"""sethop — cross-platform installer, mode switcher and dashboard for openhop."""

__version__ = "1.10.0"

# Pinned upstream openhop revision and archive metadata. Kept in sync with
# release.json (enforced by tests).
OPENHOP_VERSION = "e796fe9"
OPENHOP_SRC_NAME = "openhop-e796fe9"
OPENHOP_ZIP_URL = "https://openhop.cfd/download/openhop-source-e796fe9.zip"
OPENHOP_ZIP_SHA256 = "b123023567491ebb9fa74600e011e851e31952d2b5959ac3cdd5cf170906b94a"
OPENHOP_EXE_URL = "https://openhop.cfd/download/openhop.exe"
# openhop.exe is served from a stable "latest" URL; this pin is the 4.1.4
# build (commit 0b97222) published at https://openhop.cfd/llms.txt.
OPENHOP_EXE_VERSION = "4.1.4"
OPENHOP_EXE_SHA256 = "65d78384ad92154ae5bc5ba219c13f4c1ccde3f765ec22577fadf3a7ea71a96a"

REPO_RAW_BASE = "https://raw.githubusercontent.com/d43m0n1z3r/sethop/main"
