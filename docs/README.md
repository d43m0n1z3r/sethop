# sethop

Automated installer for openhop on Windows, Linux, and macOS.

**This is a wrapper script** around the official openhop project from [openhop.cfd](https://openhop.cfd).
openhop is an independent, unofficial project that works around OpenCode's free-tier limit.

---

## 📖 Table of Contents

- [About openhop](#about-openhop)
- [Features](#features)
- [Installation](#installation)
  - [Windows](#windows)
  - [Linux](#linux)
  - [macOS](#macos)
- [Usage](#usage)
- [Switching Modes](#switching-modes)
- [Configuration](#configuration)
- [Troubleshooting](#troubleshooting)
- [Uninstallation](#uninstallation)
- [Architecture](#architecture)
- [License](#license)

---

## About openhop

openhop is free and open source (MIT License). It:

- **Watches** OpenCode's log for the free limit message
- **Hops** to a fresh internet address via Cloudflare WARP (~10 seconds)
- **Continues** your chat automatically by sending "continue"

Original project: https://openhop.cfd
Source: https://openhop.cfd (Download source zip)
License: MIT (Copyright (c) 2026 Avatar (ShadowySphinX), Modifications Copyright (c) 2026 openhop)

---

## Features

### ✨ Cross-Platform Support

- **Windows** — PowerShell installer with automatic WARP setup
- **Linux** — Bash installer with systemd services (Debian/Ubuntu/Kali/Fedora/Arch/openSUSE/NixOS)
- **macOS** — Bash installer with Homebrew support

### 🎯 Two Installation Modes

#### Unlimited Mode (Default)
- WARP + openhop + automatic quota rotation
- Perfect for free-tier OpenCode users
- Edge pinning for better hit rate
- Automatic "continue" when limit is hit

#### Account Mode
- No routing, direct connection
- For paid OpenCode accounts
- No quota limits to worry about
- Lightweight, no background services

### 🔄 Mode Switching

Switch between unlimited and account modes anytime:
- Linux: `./toggle.sh unlimited` / `./toggle.sh account`
- Windows: `.\toggle.ps1 unlimited` / `.\toggle.ps1 account`
- macOS: `./toggle.sh unlimited` / `./toggle.sh account`

### 🎨 Beautiful Experience

- ASCII art banners
- Progress indicators
- Color-coded output
- Silent, clean installation

---

## Installation

### Windows

#### Prerequisites
- Windows 10 or 11 (64-bit)
- Administrator privileges
- OpenCode Desktop or CLI installed
- Internet connection

#### Quick Install

```powershell
# Download the installer
curl.exe -fsSLo install.ps1 https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.ps1

# Run it (right-click -> Run with PowerShell)
powershell -ExecutionPolicy Bypass -File installers\install.ps1
```

#### Account Mode

```powershell
powershell -ExecutionPolicy Bypass -File installers\install.ps1 -Account
```

#### What Gets Installed
- Cloudflare WARP (Windows installer)
- openhop.exe (downloaded from openhop.cfd)
- Desktop shortcut to openhop
- First-time setup wizard

#### First Run
1. Complete the setup in the openhop window
2. Accept WARP terms
3. Let openhop configure OpenCode
4. Use OpenCode as normal

---

### Linux

#### Prerequisites
- Linux with systemd (Debian/Ubuntu/Kali/Fedora/Arch/openSUSE/NixOS)
- Python 3
- curl
- `/dev/net/tun` (TUN device for WARP)
- sudo access

#### Quick Install

```bash
curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash
```

Or download and run:
```bash
chmod +x installers/install.sh
./installers/install.sh
```

#### Account Mode

```bash
curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash -s -- --account
```

#### What Gets Installed
- Cloudflare WARP (via apt/dnf/pacman/zypper)
- openhop source (downloaded from openhop.cfd)
- systemd services (keeper + guard)
- Lane shim (`~/.local/bin/opencode`)
- Sudoers configuration

#### First Run
Close and reopen your terminal, then:
```bash
opencode
```

---

### macOS

#### Prerequisites
- macOS 10.14 (Mojave) or later
- Homebrew (recommended) or manual WARP installation
- OpenCode Desktop or CLI installed
- sudo access

#### Quick Install

```bash
# Install with Homebrew (recommended)
curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash
```

Or download and run:
```bash
chmod +x installers/install.sh
./installers/install.sh
```

#### Account Mode

```bash
curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash -s -- --account
```

#### What Gets Installed
- Cloudflare WARP (via Homebrew or manual download)
- openhop source (downloaded from openhop.cfd)
- launchd agents (alternative to systemd)
- Lane shim (`~/.local/bin/opencode`)

#### First Run
Close and reopen your terminal, then:
```bash
opencode
```

---

## Usage

### Interactive Dashboard

A beautiful interactive CLI dashboard is included for real-time monitoring:

**Linux / macOS:**
```bash
# From anywhere (after installation)
sethop-dash

# Or from project directory
./dashboard/dashboard-launcher.sh
```

**Windows:**
```cmd
# From anywhere (after installation)
sethop-dash

# Or from project directory
dashboard\dashboard.bat
```

**Dashboard Features:**
- Real-time WARP link monitoring (with Cloudflare trace fallback)
- Live service status (`guard`, `keeper`, `warp-svc`, `launchd`, Windows)
- OpenCode quota hit detection (logfmt-aware timestamps & messages)
- Scrollable Activity & OpenCode log viewer (`[l]`), command output viewer (`[o]`), and Help/diagnostics (`[?]`)
- Interactive controls:
  - `[h]` Hop (force new IP)
  - `[d]` Doctor (health check)
  - `[t]` Toggle mode (unlimited/account, with confirmation)
  - `[c]` / `[s]` Connect / disconnect WARP
  - `[1]` / `[0]` Start / stop services
  - `[r]` Refresh · `[p]` Pause · `[+/-]` Interval · `[q]` Quit

The dashboard auto-refreshes every 2 seconds and shows:
- Current mode (unlimited/account)
- WARP connection status and egress IP
- Service status across all platforms
- Rotation statistics
- Last quota hit time

### Windows

After installation, openhop lives in the **tray** (icons by the clock):

- **Green dot** — Everything working
- **Amber dot** — Working but needs attention
- **Red dot** — OpenCode can't work right now

**Click the icon** to open openhop. **Right-click** for quick actions:
- Get a new IP
- Fix everything
- Quit openhop

**Manual controls:**
```powershell
openhop.exe --hop      # force fresh identity
openhop.exe --doctor   # health check
openhop.exe --tray     # start in tray
```

### Linux

After installation, just run:
```bash
opencode
```

The lane shim handles everything automatically.

**Manual controls:**
```bash
opencode-unlimited-hop            # force fresh identity
opencode-unlimited-doctor         # health check
./dashboard/dashboard-launcher.sh # launch interactive dashboard
```

**Check services:**
```bash
systemctl --user status opencode-unlimited-guard.service
sudo systemctl status opencode-unlimited-keeper.service
```

### macOS

After installation, just run:
```bash
opencode
```

**Manual controls:**
```bash
opencode-unlimited-hop            # force fresh identity
opencode-unlimited-doctor         # health check
./dashboard/dashboard-launcher.sh # launch interactive dashboard
```

**Check launchd agents:**
```bash
launchctl list | grep opencode
```

---

## Switching Modes

### Linux / macOS

```bash
cd <repo-dir>
./installers/toggle.sh unlimited   # enable routing
./installers/toggle.sh account     # disable routing
./installers/toggle.sh status      # show current mode
```

### Windows

```powershell
.\installers\toggle.ps1 unlimited   # enable routing
.\installers\toggle.ps1 account     # disable routing
```

### What Happens

**Unlimited Mode:**
- Installs/verifies WARP
- Installs/verifies openhop
- Starts systemd/launchd services
- Enables lane shim
- Enables automatic quota rotation

**Account Mode:**
- Stops systemd/launchd services
- Restores original opencode binary
- Disables lane shim
- WARP remains installed (for quick switch back)
- opencode uses your normal network

---

## Configuration

### Connection Type (Windows)

Open openhop → Advanced → Connection type:

- **Only OpenCode** (recommended) — Only OpenCode goes through WARP
- **Whole PC** — Everything goes through WARP
- **Clean endpoint** — Pinned to unthrottled Cloudflare IP
- **Tor** — Routes through Tor (openhop downloads it)
- **Custom proxies** — Your SOCKS5/HTTP pool

### Linux / macOS

Edit `~/.local/share/opencode-unlimited/config.json` (if exists) or use WARP CLI:

```bash
warp-cli settings
```

### Environment Variables

```bash
# Linux / macOS
export HTTP_PROXY=http://127.0.0.1:40000
export HTTPS_PROXY=http://127.0.0.1:40000

# Windows
set HTTP_PROXY=http://127.0.0.1:40000
set HTTPS_PROXY=http://127.0.0.1:40000
```

---

## Troubleshooting

### Windows

**"Windows protected your PC" warning:**
- Click "More info" → "Run anyway"
- openhop isn't signed yet (paid certificate)

**openhop doesn't open:**
- Wait a minute (first start is slow)
- Check tray (click `^` by clock)
- Check antivirus (Windows Security → Protection history)
- Look for WebView2 or .NET errors

**OpenCode says "Unable to connect":**
- Open openhop → "Fix everything"
- Background service not running

**WARP keeps "Connecting…":**
- Network blocking Cloudflare
- Try "Advanced → Connection type → Clean endpoint"
- Try Tor in restricted countries

### Linux

**WARP keeps disconnecting/reconnecting:**
- Normal when zen-guard is rotating IPs
- Should only happen on limit hit, not constantly

**Sudoers error:**
- Script fixes automatically
- Manual fix: `sudo tee /etc/sudoers.d/opencode-unlimited`

**Services not running:**
```bash
sudo systemctl restart opencode-unlimited-keeper.service
systemctl --user restart opencode-unlimited-guard.service
```

**Egress not Cloudflare:**
```bash
opencode-unlimited-doctor
```

### macOS

**Homebrew not found:**
```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

**launchd agents not running:**
```bash
launchctl load ~/Library/LaunchAgents/opencode-unlimited.plist
```

---

## Uninstallation

### Windows

1. Open openhop
2. Switch to **Advanced**
3. Press **Uninstall** (under Setup)
4. Delete `openhop.exe` and `install.ps1`

To remove WARP:
- Uninstall via "Add or remove programs"
- Or run Cloudflare WARP installer → Uninstall

### Linux

```bash
cd ~/.local/share/opencode-unlimited
bash uninstall.sh
```

To remove WARP:
```bash
sudo apt remove cloudflare-warp  # Debian/Ubuntu
sudo dnf remove cloudflare-warp  # Fedora
sudo pacman -R cloudflare-warp   # Arch
```

Remove repository:
```bash
sudo rm /etc/apt/sources.list.d/cloudflare-client.list  # Debian/Ubuntu
sudo rm /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
```

### macOS

```bash
cd ~/.local/share/opencode-unlimited
bash uninstall.sh
```

To remove WARP:
```bash
brew uninstall cloudflare-warp
```

---

## Architecture

### How It Works

**Lane Shim (`~/.local/bin/opencode` on Linux/macOS, openhop.exe on Windows):**
- Pins opencode.ai to a random IPv6 edge from DNS pool
- Forces requests through WARP (port 40000)
- Every launch = fresh `(edge, /64)` combo

**Systemd/launchd Services:**
- **Keeper** — Manages WARP connection, keeps it alive
- **Guard** — Watches opencode's log for quota hits, triggers rotation

**Quota Detection:**
1. Guard reads opencode's log
2. Spots "free usage limit" message
3. Restarts keeper → new WARP IP
4. Clears limit banner
5. Sends "continue" to chat

**Flow:**
```
OpenCode → Lane Shim → WARP (port 40000) → Cloudflare → Fresh IPv6 /64
```

### File Locations

**Windows:**
- openhop: `%LOCALAPPDATA%\sethop\openhop.exe`
- WARP: `%LOCALAPPDATA%\Cloudflare\Cloudflare WARP\`
- Config: `%LOCALAPPDATA%\openhop\`

**Linux:**
- openhop: `~/.local/share/opencode-unlimited/`
- WARP: `/usr/bin/warp-cli`
- Services: `/etc/systemd/system/opencode-unlimited-keeper.service`
- Lane shim: `~/.local/bin/opencode`

**macOS:**
- openhop: `~/.local/share/opencode-unlimited/`
- WARP: `/usr/local/bin/warp-cli` (Homebrew)
- Agents: `~/Library/LaunchAgents/opencode-unlimited.plist`
- Lane shim: `~/.local/bin/opencode`

---

## License

This installer script is licensed under the MIT License (see [LICENSE](LICENSE)).

openhop itself is licensed under the MIT License:
- Copyright (c) 2026 Avatar (ShadowySphinX)
- Modifications Copyright (c) 2026 openhop (https://openhop.cfd)

This script downloads openhop from the official source and does not redistribute their code.
All openhop-related functionality is provided by the openhop project itself.

---

## Disclaimer

openhop is an independent, unofficial project. It isn't affiliated with or endorsed by OpenCode or Cloudflare. It works around OpenCode's free-tier limit; use it at your own risk and follow the terms of the services you use.

---

## Credits

**openhop** · [openhop.cfd](https://openhop.cfd) · based on the original
[Opencode Unlimited](https://github.com/ShadowySphinX/Opencode-Unlimited-Limit-Bypass-) by **Avatar (ShadowySphinX)**.

**This automated setup** — Cross-platform installer with mode switching
