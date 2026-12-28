"""Pure, testable platform-detection and installer robustness helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

SUPPORTED_UBUNTU_CODENAMES = frozenset({"focal", "jammy", "noble", "oracular", "plucky"})
SUPPORTED_DEBIAN_CODENAMES = frozenset({"bullseye", "bookworm", "trixie"})
SUPPORTED_APT_CODENAMES = SUPPORTED_UBUNTU_CODENAMES | SUPPORTED_DEBIAN_CODENAMES
DEB822_CODENAMES = frozenset({"bookworm", "trixie", "jammy", "noble", "oracular", "plucky"})


@dataclass
class AptRepoPlan:
    ok: bool
    codename: str = ""
    repo_format: str = "legacy"  # "deb822" or "legacy"
    target_file: str = "/etc/apt/sources.list.d/cloudflare-client.list"
    stale_file: str = "/etc/apt/sources.list.d/cloudflare-client.sources"
    content: str = ""
    error: str = ""


def parse_os_release(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def resolve_apt_repo(
    os_release_text: str,
    keyring_path: str = "/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg",
) -> AptRepoPlan:
    """Resolve Cloudflare WARP apt codename and deb822 vs legacy list format."""
    fields = parse_os_release(os_release_text)
    version_code = fields.get("VERSION_CODENAME", "").lower()
    ubuntu_code = fields.get("UBUNTU_CODENAME", "").lower()
    id_val = fields.get("ID", "").lower()
    id_like = fields.get("ID_LIKE", "").lower().split()

    codename = ""
    if version_code in SUPPORTED_APT_CODENAMES:
        codename = version_code
    elif ubuntu_code in SUPPORTED_UBUNTU_CODENAMES:
        codename = ubuntu_code
    elif "ubuntu" in id_like or id_val == "ubuntu":
        return AptRepoPlan(
            ok=False,
            error=(
                f"Unsupported Ubuntu/derivative codename {version_code or ubuntu_code or 'unknown'!r}. "
                f"Supported: {', '.join(sorted(SUPPORTED_UBUNTU_CODENAMES))}."
            ),
        )
    elif "debian" in id_like or id_val == "debian":
        return AptRepoPlan(
            ok=False,
            error=(
                f"Unsupported Debian/derivative codename {version_code or 'unknown'!r}. "
                f"Supported: {', '.join(sorted(SUPPORTED_DEBIAN_CODENAMES))}."
            ),
        )
    else:
        return AptRepoPlan(
            ok=False,
            error=(
                f"Unsupported apt distribution {id_val or 'unknown'!r} "
                f"(codename={version_code or 'unknown'!r}). Install cloudflare-warp manually."
            ),
        )

    if codename in DEB822_CODENAMES:
        content = (
            "Types: deb\n"
            "URIs: https://pkg.cloudflareclient.com/\n"
            f"Suites: {codename}\n"
            "Components: main\n"
            f"Signed-By: {keyring_path}\n"
        )
        return AptRepoPlan(
            ok=True,
            codename=codename,
            repo_format="deb822",
            target_file="/etc/apt/sources.list.d/cloudflare-client.sources",
            stale_file="/etc/apt/sources.list.d/cloudflare-client.list",
            content=content,
        )

    content = f"deb [signed-by={keyring_path}] https://pkg.cloudflareclient.com/ {codename} main\n"
    return AptRepoPlan(
        ok=True,
        codename=codename,
        repo_format="legacy",
        target_file="/etc/apt/sources.list.d/cloudflare-client.list",
        stale_file="/etc/apt/sources.list.d/cloudflare-client.sources",
        content=content,
    )


def is_windows_store_python_stub(path: str) -> bool:
    """Return True if path points to a Microsoft Store WindowsApps alias stub."""
    norm = path.replace("/", "\\").lower()
    return "\\microsoft\\windowsapps\\" in norm or norm.endswith("\\windowsapps\\python.exe") or norm.endswith("\\windowsapps\\python3.exe")


def linux_routing_prereq_message(has_systemd: bool, has_tun: bool, is_wsl: bool = False) -> Tuple[bool, str]:
    """Validate Linux routing-mode prerequisites with actionable remediation."""
    if has_systemd and has_tun:
        return True, "ok"
    hints = []
    if not has_systemd:
        if is_wsl:
            hints.append("Enable systemd in /etc/wsl.conf ([boot] systemd=true) and run `wsl --shutdown`")
        else:
            hints.append("systemd is required for routing mode; use `--account` or `--no-warp` on non-systemd systems")
    if not has_tun:
        if is_wsl:
            hints.append("Load tun module (`sudo modprobe tun`) or verify /dev/net/tun in WSL2")
        else:
            hints.append("/dev/net/tun is missing — enable TUN in your container/VM settings or use `--account`")
    return False, "; ".join(hints)


__all__ = [
    "AptRepoPlan",
    "DEB822_CODENAMES",
    "SUPPORTED_APT_CODENAMES",
    "SUPPORTED_DEBIAN_CODENAMES",
    "SUPPORTED_UBUNTU_CODENAMES",
    "is_windows_store_python_stub",
    "linux_routing_prereq_message",
    "parse_os_release",
    "resolve_apt_repo",
]
