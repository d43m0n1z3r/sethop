# sethop Documentation

Complete documentation for the openhop automated setup project.

---

## Table of Contents

1. [Project Overview](#project-overview)
2. [Architecture](#architecture)
3. [Installation Details](#installation-details)
4. [Mode Switching](#mode-switching)
5. [Configuration](#configuration)
6. [Troubleshooting Guide](#troubleshooting-guide)
7. [Development](#development)
8. [Security Considerations](#security-considerations)
9. [Contributing](#contributing)

---

## Project Overview

### What is sethop?

sethop is a cross-platform automated installer for [openhop](https://openhop.cfd), an open-source tool that works around OpenCode's free-tier usage limit by automatically switching to a fresh internet address when the limit is reached.

### Why This Project Exists

The original openhop project provides excellent functionality but requires manual installation steps:

1. Downloading the source zip
2. Running platform-specific installers
3. Configuring WARP manually
4. Setting up systemd/launchd services
5. Configuring sudoers permissions

This project automates all of that with:
- **One-line installation** across Windows, Linux, and macOS
- **Mode switching** between unlimited (free tier) and account (paid) modes
- **Beautiful UI** with ASCII art and progress indicators
- **Comprehensive documentation** for all platforms

### Key Features

- ✅ Cross-platform support (Windows, Linux, macOS)
- ✅ One-line installation
- ✅ Automatic WARP setup
- ✅ Mode switching (unlimited/account)
- ✅ Systemd/launchd service management
- ✅ Animated installation experience
- ✅ Comprehensive error handling
- ✅ MIT licensed

---

## Architecture

### High-Level Flow

```
User runs installer
    ↓
Detect platform (Windows/Linux/macOS)
    ↓
Check prerequisites
    ↓
Install Cloudflare WARP
    ↓
Download openhop
    ↓
Run openhop installer
    ↓
Configure services (systemd/launchd)
    ↓
Verify installation
    ↓
Display success message
```

### Platform-Specific Components

#### Windows

| Component | Technology | Location |
|---|---|---|
| Installer | PowerShell | `install.ps1` |
| Toggle | PowerShell | `toggle.ps1` |
| WARP | MSI installer | `%LOCALAPPDATA%\Cloudflare\Cloudflare WARP\` |
| openhop | Executable | `%LOCALAPPDATA%\sethop\openhop.exe` |
| Services | Windows Services | `warp-svc`, `openhop background` |
| Configuration | Registry | `HKCU\Software\openhop` |

#### Linux

| Component | Technology | Location |
|---|---|---|
| Installer | Bash | `install.sh` |
| Toggle | Bash | `toggle.sh` |
| WARP | Package (apt/dnf/pacman) | `/usr/bin/warp-cli` |
| openhop | Source | `~/.local/share/opencode-unlimited/` |
| Services | systemd | `/etc/systemd/system/opencode-unlimited-keeper.service` |
| Lane Shim | Wrapper script | `~/.local/bin/opencode` |
| Configuration | JSON | `~/.local/share/opencode-unlimited/config.json` |

#### macOS

| Component | Technology | Location |
|---|---|---|
| Installer | Bash | `install.sh` |
| Toggle | Bash | `toggle.sh` |
| WARP | Homebrew cask | `/usr/local/bin/warp-cli` |
| openhop | Source | `~/.local/share/opencode-unlimited/` |
| Services | launchd | `~/Library/LaunchAgents/opencode-unlimited.plist` |
| Lane Shim | Wrapper script | `~/.local/bin/opencode` |
| Configuration | JSON | `~/.local/share/opencode-unlimited/config.json` |

### Service Architecture

#### Linux (systemd)

**Keeper Service (root):**
- Path: `/etc/systemd/system/opencode-unlimited-keeper.service`
- Runs as: root
- Purpose: Manages WARP connection, keeps it alive
- Actions: Connect/disconnect WARP, handle rotation requests

**Guard Service (user):**
- Path: `~/.config/systemd/user/opencode-unlimited-guard.service`
- Runs as: current user
- Purpose: Watches OpenCode logs for quota hits
- Actions: Detect limit, trigger keeper restart, send "continue"

#### macOS (launchd)

**Launchd Agent:**
- Path: `~/Library/LaunchAgents/opencode-unlimited.plist`
- Runs as: current user
- Purpose: Combines keeper + guard functionality
- Actions: Manage WARP, watch logs, trigger rotation

#### Windows (Windows Services)

**WARP Service:**
- Name: `warp-svc`
- Runs as: SYSTEM
- Purpose: WARP background service

**openhop Background:**
- Name: `openhop background`
- Runs as: current user
- Purpose: OpenCode log watching, quota detection

### Lane Shim Architecture

The lane shim wraps the real OpenCode binary:

```
User runs: opencode
    ↓
Lane shim executes
    ↓
1. Resolves opencode.ai AAAA records
2. Picks random IPv6 edge
3. Creates mount namespace (Linux/macOS)
4. Writes /etc/hosts (edge pinning)
5. Generates random machine-id
6. Sets HTTP_PROXY=127.0.0.1:40000
7. Executes real opencode
    ↓
OpenCode runs with:
- Pinned edge
- WARP proxy
- Fresh identity
```

---

## Installation Details

### Windows Installation Flow

1. **Privilege Check**
   - Verify running as Administrator
   - Exit if not admin

2. **Prerequisites Check**
   - Windows 10/11 (64-bit)
   - curl available

3. **Account Mode Check**
   - If `-Account` flag: skip routing, exit

4. **WARP Installation**
   - Check if already installed
   - Download MSI installer from Cloudflare
   - Run silent install
   - Cleanup installer

5. **openhop Download**
   - Check if already downloaded
   - Download from openhop.cfd
   - Save to `%LOCALAPPDATA%\sethop\`

6. **First-Time Setup**
   - Launch openhop.exe
   - User completes setup wizard
   - Accept WARP terms
   - Configure OpenCode

7. **Verification**
   - Check WARP installation
   - Check openhop.exe exists
   - Create desktop shortcut

8. **Success Message**
   - Display ASCII art box
   - Show next steps

### Linux Installation Flow

1. **Privilege Check**
   - Verify not running as root
   - Exit if root

2. **Prerequisites Check**
   - systemd available
   - python3 available
   - curl available
   - /dev/net/tun exists

3. **Distro Detection**
   - Detect package manager (apt/dnf/pacman/zypper/brew)
   - Handle macOS detection

4. **Account Mode Check**
   - If `--account` flag: skip routing, exit

5. **WARP Installation**
   - Check if already installed
   - Add Cloudflare repository (Linux)
   - Install via package manager
   - Or install via Homebrew (macOS)

6. **openhop Download**
   - Check if already downloaded
   - Download from openhop.cfd
   - Extract to `~/.local/share/sethop/`

7. **Run openhop Installer**
   - Execute `bash install.sh` in openhop source
   - Configure WARP
   - Setup systemd services
   - Install lane shim

8. **Sudoers Configuration**
   - Create `/etc/sudoers.d/opencode-unlimited`
   - Allow passwordless keeper restart

9. **Service Restart**
   - Restart keeper service
   - Restart guard service

10. **Verification**
    - Check warp-cli exists
    - Check services running
    - Check egress IP
    - Check lane shim

11. **Success Message**
    - Display ASCII art box
    - Show next steps

### macOS Installation Flow

Similar to Linux, with these differences:

1. **Package Manager**
   - Use Homebrew instead of apt/dnf/pacman
   - Install Homebrew if not found

2. **WARP Installation**
   - `brew install --cask cloudflare-warp`

3. **Services**
   - Use launchd instead of systemd
   - Create `~/Library/LaunchAgents/opencode-unlimited.plist`

4. **Verification**
   - Check launchd agents instead of systemd

---

## Mode Switching

### Unlimited Mode

**Purpose:** Enable automatic quota rotation for free-tier OpenCode

**What Happens:**

1. **Verify WARP**
   - Check if warp-cli exists
   - If not, attempt installation

2. **Verify openhop**
   - Check if openhop source exists
   - If not, download and install

3. **Configure Sudoers**
   - Create passwordless sudo entry for keeper restart

4. **Start Services**
   - Linux: `systemctl restart opencode-unlimited-keeper`
   - Linux: `systemctl --user restart opencode-unlimited-guard`
   - macOS: `launchctl load opencode-unlimited.plist`
   - Windows: Start openhop.exe

5. **Enable Lane Shim**
   - Restore/openhop lane shim to `~/.local/bin/opencode`
   - Set executable permissions

**Result:** OpenCode automatically hops to fresh IPs when quota is hit

### Account Mode

**Purpose:** Disable routing for paid OpenCode accounts

**What Happens:**

1. **Stop Services**
   - Linux: `systemctl stop opencode-unlimited-keeper`
   - Linux: `systemctl --user stop opencode-unlimited-guard`
   - macOS: `launchctl unload opencode-unlimited.plist`
   - Windows: Stop openhop.exe process

2. **Restore Original opencode**
   - Remove lane shim from `~/.local/bin/opencode`
   - Restore original binary from backup
   - Or symlink to `~/.opencode/bin/opencode`

3. **WARP Remains Installed**
   - Keep WARP for quick switch back
   - User can disable manually if desired

**Result:** OpenCode uses direct connection with normal network

### Toggle Command Reference

#### Linux / macOS

```bash
./toggle.sh unlimited   # Enable routing
./toggle.sh account     # Disable routing
```

#### Windows

```powershell
.\toggle.ps1 unlimited   # Enable routing
.\toggle.ps1 account     # Disable routing
```

---

## Configuration

### Connection Types

#### Only OpenCode (Recommended)
- Only OpenCode traffic goes through WARP
- Browser, games, calls stay on normal connection
- No interruption when openhop switches IP

#### Whole PC
- All traffic goes through WARP
- System-wide VPN-like behavior
- May affect other applications

#### Clean Endpoint
- WARP pinned to unthrottled Cloudflare IP
- Bypasses some network restrictions
- Useful when Cloudflare is slow/blocked

#### Tor
- Routes through Tor network
- openhop downloads Tor automatically
- New circuit per hop
- Slower but more private

#### Custom Proxies
- Your own SOCKS5/HTTP proxy pool
- Round-robin rotation
- Manual configuration required

### Environment Variables

```bash
# Linux / macOS
export HTTP_PROXY=http://127.0.0.1:40000
export HTTPS_PROXY=http://127.0.0.1:40000
export NO_PROXY=127.0.0.1,localhost,::1

# Windows PowerShell
$env:HTTP_PROXY = "http://127.0.0.1:40000"
$env:HTTPS_PROXY = "http://127.0.0.1:40000"
$env:NO_PROXY = "127.0.0.1,localhost,::1"

# Windows CMD
set HTTP_PROXY=http://127.0.0.1:40000
set HTTPS_PROXY=http://127.0.0.1:40000
set NO_PROXY=127.0.0.1,localhost,::1
```

### WARP CLI Commands

```bash
# Check status
warp-cli status

# Connect/Disconnect
warp-cli connect
warp-cli disconnect

# View settings
warp-cli settings

# Set connection type
warp-cli settings
# Then choose from menu
```

### openhop Configuration Files

#### Linux / macOS

```
~/.local/share/opencode-unlimited/config.json
```

Contains:
- Connection type
- Proxy settings
- Edge preferences
- Log paths

#### Windows

```
%LOCALAPPDATA%\openhop\config.json
```

Same as Linux/macOS but in Windows AppData.

---

## Interactive Dashboard

### Overview

The sethop includes an interactive CLI dashboard for real-time monitoring of your openhop installation. It provides a beautiful terminal-based interface to:

- Monitor WARP connection status
- Track rotation statistics
- View service status across all platforms
- Detect quota hits from OpenCode logs
- Execute common commands with keyboard shortcuts

### Starting the Dashboard

**Linux / macOS:**
```bash
# From the project directory
./dashboard/dashboard-launcher.sh

# Or if installed to system
sethop-dash
```

**Windows:**
```cmd
# From the project directory
dashboard.bat
```

### Dashboard Features

#### Real-Time Monitoring

The dashboard displays:

- **Platform & Mode:** Shows current platform (Windows/Linux/macOS) and mode (unlimited/account)
- **WARP Status:** Connection status (connected/disconnected/not installed) and egress IP
- **Services:** Status of systemd services (Linux), launchd agents (macOS), or Windows Services
- **Statistics:** Rotation count and last quota hit time
- **Auto-refresh:** Updates every 2 seconds

#### Visual Indicators

- `●` **Green** — Connected, active, healthy
- `◐` **Amber** — Connecting, ToS required, warning, account mode
- `○` **Gray** — Disconnected, inactive, not installed
- `✕` **Red** — Failed, error, daemon down

#### Keyboard Controls

| Key | Action |
|---|---|
| `h` | Hop (force new IP) |
| `d` | Doctor (run health check in scrollable viewer) |
| `t` | Toggle mode (unlimited ↔ account, with confirmation) |
| `c` / `s` | Connect / disconnect Cloudflare WARP |
| `1` / `0` | Start / stop openhop services |
| `l` | Open scrollable Activity & OpenCode logs (`Tab` switches) |
| `o` | View output from the last command |
| `p` | Pause / resume auto-refresh |
| `+` / `-` | Adjust refresh interval (1s–30s) |
| `Tab` / `←→` | Move focus across quick actions (`Enter` runs) |
| `r` | Refresh dashboard manually |
| `?` | Help & environment diagnostics |
| `q` / `Esc` | Close overlay or quit |

### Dashboard Architecture

The dashboard is built with Python and the `blessed` library for cross-platform TUI support:

```
dashboard.py
    ↓
Detect platform (Windows/Linux/macOS)
    ↓
Setup paths (platform-specific)
    ↓
Main loop:
    ├─ Check mode (unlimited/account)
    ├─ Check WARP status
    ├─ Check services
    ├─ Check quota hits
    ├─ Draw dashboard
    └─ Handle keyboard input
```

### Platform-Specific Implementation

#### Windows

- Uses `tasklist` to check openhop.exe process
- WARP status via `%LOCALAPPDATA%\Cloudflare\Cloudflare WARP\warp-cli.exe status`
- Services checked via Windows Services
- Logs in `%LOCALAPPDATA%\openhop\logs\`

#### Linux

- Checks lane shim in `~/.local/bin/opencode`
- WARP status via `warp-cli status`
- Services checked via systemd
- Logs in `~/.local/share/opencode/log/opencode.log`

#### macOS

- Similar to Linux (lane shim check)
- WARP status via `warp-cli status`
- Services checked via launchd
- Logs in `~/.local/share/opencode/log/opencode.log`

### Customization

You can customize the dashboard by editing `dashboard.py`:

**Change refresh interval:**
```python
self.refresh_interval = 2  # Change to desired seconds
```

**Add custom statistics:**
```python
def draw_stats(self):
    # Add your custom stats here
    stats += f"\n│ {f'Custom stat: {self.custom_value:<54}'} │"
```

**Add custom key bindings:**
```python
elif key == 'x':
    self.custom_action()
```

### Troubleshooting Dashboard

**Dashboard won't start:**
```bash
# Install blessed library
pip install blessed

# Or use the installer's auto-install
```

**Colors not displaying:**
- Ensure your terminal supports ANSI colors
- Try a different terminal (Windows Terminal, iTerm2, etc.)

**Services showing as unknown:**
- Check that services are actually installed
- Run `opencode-unlimited-doctor` first
- Verify paths in dashboard.py setup_paths()

**Quota hits not detected:**
- Ensure OpenCode is logging to the expected path
- Check that log file exists and is readable
- Verify log parsing logic in check_quota_hits()

---

## Troubleshooting Guide

### Windows

#### "Windows protected your PC" Warning

**Cause:** openhop.exe isn't signed with a paid certificate

**Solution:**
1. Click "More info"
2. Click "Run anyway"
3. Consider adding exception in antivirus

#### openhop Doesn't Open

**Cause 1:** First start is slow (Windows SmartScreen scan)

**Solution:** Wait 1-2 minutes, don't double-click

**Cause 2:** Already running in tray

**Solution:** Click `^` by clock, check for openhop icon

**Cause 3:** Antivirus blocked it

**Solution:**
1. Open Windows Security
2. Virus & threat protection → Protection history
3. Find openhop, allow/restore

**Cause 4:** WebView2 or .NET missing

**Solution:** Install required runtime from error message

#### OpenCode Says "Unable to connect"

**Cause:** openhop background service not running

**Solution:**
1. Open openhop
2. Press "Fix everything"
3. Takes 2-3 seconds

#### WARP Keeps "Connecting…"

**Cause 1:** Network blocking Cloudflare

**Solution:**
1. Open openhop → Advanced → Connection type
2. Select "Clean endpoint"
3. Press "Test"
4. Apply fastest one

**Cause 2:** Very restricted country

**Solution:** Try Tor connection type

### Linux

#### WARP Keeps Disconnecting/Reconnecting

**Normal Behavior:** When zen-guard is rotating IPs

**Abnormal:** If happening constantly

**Cause:** Guard reacting to stale log entries

**Solution:**
```bash
opencode service restart
```

#### Sudoers Error

**Cause:** Password required for keeper restart

**Solution:**
```bash
echo "$(id -un) ALL=(root) NOPASSWD: $(command -v systemctl) stop opencode-unlimited-keeper, $(command -v systemctl) start opencode-unlimited-keeper, $(command -v systemctl) restart opencode-unlimited-keeper" | sudo tee /etc/sudoers.d/opencode-unlimited
sudo chmod 0440 /etc/sudoers.d/opencode-unlimited
sudo visudo -cf /etc/sudoers.d/opencode-unlimited
systemctl --user restart opencode-unlimited-guard.service
```

#### Services Not Running

**Cause:** Installation didn't complete properly

**Solution:**
```bash
sudo systemctl restart opencode-unlimited-keeper.service
systemctl --user restart opencode-unlimited-guard.service
```

#### Egress Not Cloudflare

**Cause:** WARP not connected or proxy not set

**Solution:**
```bash
opencode-unlimited-doctor
```

### macOS

#### Homebrew Not Found

**Cause:** Homebrew not installed

**Solution:**
```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

#### launchd Agents Not Running

**Cause:** Agents not loaded or failed to start

**Solution:**
```bash
launchctl load ~/Library/LaunchAgents/opencode-unlimited.plist
launchctl list | grep opencode
```

#### WARP Not in PATH

**Cause:** Homebrew not in PATH

**Solution:**
```bash
# Add to ~/.zshrc or ~/.bash_profile
eval "$(/opt/homebrew/bin/brew shellenv)"
```

---

## Development

### Project Structure

```
sethop/
├── installers/         # Installation scripts
│   ├── install.sh      # Linux/macOS installer
│   ├── install.ps1     # Windows installer
│   ├── toggle.sh       # Linux/macOS mode toggle
│   └── toggle.ps1      # Windows mode toggle
├── dashboard/          # Interactive dashboard
│   ├── dashboard.py    # Python TUI dashboard
│   ├── dashboard-launcher.sh  # Linux/macOS launcher
│   └── dashboard.bat    # Windows launcher
├── docs/               # Documentation
│   ├── README.md       # User documentation
│   ├── DOCUMENTATION.md # Technical documentation
│   └── LICENSE         # MIT license
└── .git/               # Git repository
```

### Adding New Platforms

To add support for a new platform:

1. Create new installer script (e.g., `install-freebsd.sh`)
2. Detect platform in existing installers
3. Implement platform-specific:
   - Package manager detection
   - WARP installation
   - Service management
   - File locations
4. Create corresponding toggle script
5. Update README.md with platform-specific instructions
6. Test thoroughly

### Adding New Features

1. Implement in all three installers (Linux, Windows, macOS)
2. Update toggle scripts
3. Update documentation
4. Test on all platforms
5. Update version numbers

### Code Style

**Bash:**
- Use `set -e` for error handling
- Use functions for reusable code
- Color output with ANSI codes
- Progress indicators for multi-step operations

**PowerShell:**
- Use `ErrorActionPreference = "Stop"`
- Use functions for reusable code
- Color output with `Write-Host -ForegroundColor`
- Verbose output with `Write-Verbose`

### Testing

**Manual Testing Checklist:**

- [ ] Fresh install on Windows 10
- [ ] Fresh install on Windows 11
- [ ] Fresh install on Ubuntu 22.04
- [ ] Fresh install on Debian 12
- [ ] Fresh install on Fedora 38
- [ ] Fresh install on Arch Linux
- [ ] Fresh install on macOS 13 (Ventura)
- [ ] Fresh install on macOS 14 (Sonoma)
- [ ] Mode switch unlimited → account
- [ ] Mode switch account → unlimited
- [ ] Reinstall on top of existing
- [ ] Uninstall on all platforms

---

## Security Considerations

### What openhop Changes

From openhop's SECURITY.md:

- **WARP settings:** Changes mode and protocol
- **OpenCode proxy:** Points to openhop's local proxy
- **Background helpers:** Two processes (keeper + guard)
- **OpenCode database:** Clears free-limit lock only
- **OpenCode app.asar:** Patches limit banner (with backup)
- **Auto-update:** Checks openhop.cfd for updates

### What This Wrapper Changes

- **Installs WARP:** Via official package manager or installer
- **Downloads openhop:** From official openhop.cfd
- **Configures sudoers:** Passwordless keeper restart
- **Creates services:** systemd/launchd/Windows services
- **Modifies PATH:** Adds `~/.local/bin` (Linux/macOS)

### Security Best Practices

1. **Verify Downloads**
   - openhop provides SHA-256 checksums
   - Verify against published checksums

2. **Review Code**
   - openhop is open source
   - Review the source zip before running

3. **Run as Non-Root**
   - Linux installer checks for root
   - Only runs sudo for specific commands

4. **Use Account Mode**
   - If you have a paid account, use account mode
   - No routing needed

5. **Monitor Network**
   - Check egress IP: `curl --proxy http://127.0.0.1:40000 https://api.ipify.org`
   - Should be Cloudflare IP range

6. **Keep Updated**
   - openhop auto-updates
   - This wrapper may need updates

### Known Risks

- **WARP Trust:** You're trusting Cloudflare with your traffic
- **openhop Trust:** You're trusting openhop with OpenCode traffic
- **Sudoers:** Passwordless sudo for keeper restart
- **System Changes:** Modifies system services and configuration

---

## Contributing

### How to Contribute

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Test on all platforms
5. Update documentation
6. Submit a pull request

### Contribution Guidelines

- **Code:** Follow existing code style
- **Documentation:** Update README.md and DOCUMENTATION.md
- **Testing:** Test on at least 2 platforms
- **Commits:** Use clear commit messages
- **License:** MIT license applies to contributions

### Reporting Issues

When reporting issues, include:

- Platform (Windows/Linux/macOS + version)
- openhop version
- Steps to reproduce
- Expected behavior
- Actual behavior
- Error messages/logs

### Feature Requests

When requesting features:

- Describe the use case
- Explain why it's needed
- Suggest implementation approach
- Consider platform differences

---

## Appendix

### Useful Commands

#### Linux

```bash
# Check WARP status
warp-cli status

# Check services
systemctl --user status opencode-unlimited-guard.service
sudo systemctl status opencode-unlimited-keeper.service

# Check egress
curl --proxy http://127.0.0.1:40000 https://api.ipify.org

# View logs
journalctl --user -u opencode-unlimited-guard.service -f
sudo journalctl -u opencode-unlimited-keeper.service -f

# OpenCode logs
tail -f ~/.local/share/opencode/log/opencode.log
```

#### macOS

```bash
# Check WARP status
warp-cli status

# Check launchd agents
launchctl list | grep opencode

# Check egress
curl --proxy http://127.0.0.1:40000 https://api.ipify.org

# View logs
log stream --predicate 'process == "opencode"' --level debug
```

#### Windows

```powershell
# Check WARP status
& "$env:LOCALAPPDATA\Cloudflare\Cloudflare WARP\warp-cli.exe" status

# Check processes
Get-Process | Where-Object {$_.Name -like "*opencode*"}

# Check egress
Invoke-WebRequest -Uri "https://api.ipify.org" -Proxy "http://127.0.0.1:40000"

# View logs
Get-Content "$env:LOCALAPPDATA\openhop\logs\*.log" -Tail 50 -Wait
```

### File Locations Summary

| File | Windows | Linux | macOS |
|---|---|---|---|
| openhop | `%LOCALAPPDATA%\sethop\openhop.exe` | `~/.local/share/opencode-unlimited/` | `~/.local/share/opencode-unlimited/` |
| WARP | `%LOCALAPPDATA%\Cloudflare\Cloudflare WARP\` | `/usr/bin/warp-cli` | `/usr/local/bin/warp-cli` |
| Lane shim | N/A (openhop.exe handles it) | `~/.local/bin/opencode` | `~/.local/bin/opencode` |
| Config | `%LOCALAPPDATA%\openhop\config.json` | `~/.local/share/opencode-unlimited/config.json` | `~/.local/share/opencode-unlimited/config.json` |
| Logs | `%LOCALAPPDATA%\openhop\logs\` | `~/.local/share/opencode-unlimited/logs/` | `~/.local/share/opencode-unlimited/logs/` |
| Services | Windows Services | systemd | launchd |

### Support

- **openhop Official:** https://openhop.cfd
- **OpenCode:** https://opencode.ai
- **Cloudflare WARP:** https://one.one.one.one/

---

*Last updated: December 2026*
