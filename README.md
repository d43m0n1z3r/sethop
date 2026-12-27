# openhop automated setup

Automated installer for openhop on Debian/Ubuntu/Kali Linux.

**This is a wrapper script** around the official openhop project from [openhop.cfd](https://openhop.cfd).
openhop is an independent, unofficial project that works around OpenCode's free-tier limit.

## About openhop

openhop is free and open source (MIT License). It:
- Watches OpenCode's log for the free limit message
- Hops to a fresh internet address via Cloudflare WARP (~10 seconds)
- Continues your chat automatically by sending "continue"

Original project: https://openhop.cfd
Source: https://openhop.cfd (Download source zip)
License: MIT (Copyright (c) 2026 Avatar (ShadowySphinX), Modifications Copyright (c) 2026 openhop)

## Options

### --account (Account mode)

Install without routing. Use this if:
- You have a paid OpenCode account (no quota limits)
- You want to use your normal network connection
- You plan to enable routing later with toggle.sh

With `--account`:
- No WARP is installed
- No lane shim is installed
- opencode uses your normal network
- No systemd services are created

```bash
curl -fsSL https://raw.githubusercontent.com/<user>/<repo>/main/install.sh | bash -- --account
```

To enable routing later, use the toggle script (see "Switching modes" below).

## Installation modes

### Full install (default)

Installs WARP + openhop lane shim + systemd services. This is the complete setup for free-tier OpenCode:

- **WARP** — `/64` rotation via Cloudflare
- **Lane shim** — edge pinning + automatic quota detection
- **Systemd services** — keeper (manages WARP) + guard (watches for quota, auto-rotates)

Run:
```bash
curl -fsSL https://raw.githubusercontent.com/<user>/<repo>/main/install.sh | bash
```

### Account mode (--account)

Skips all routing and automation. Use this if you have a paid OpenCode account:

- **No WARP** — uses your normal network
- **No lane shim** — opencode runs normally
- **No services** — nothing to manage

Run:
```bash
curl -fsSL https://raw.githubusercontent.com/<user>/<repo>/main/install.sh | bash -- --account
```

Then just run opencode normally:
```bash
opencode
```

**Which to choose?**
- **Full install** — free-tier OpenCode, automatic quota rotation
- **No routing** — paid OpenCode account, no quota limits

## Requirements

- Linux with systemd (Debian/Ubuntu/Kali/Arch/openSUSE)
- Python 3
- curl
- `/dev/net/tun` (TUN device — for WARP, not needed with --account)
- sudo access (for system-level changes, not needed with --account)

## Quick install

```bash
curl -fsSL https://raw.githubusercontent.com/<user>/<repo>/main/install.sh | bash
```

Or download and run:
```bash
chmod +x install.sh
./install.sh
```

## What gets installed (full install)

- **Cloudflare WARP** (`/usr/bin/warp-cli`) — in local proxy mode (port 40000)
- **openhop** — systemd services (keeper + guard), lane shim (`~/.local/bin/opencode`)
- **Sudoers config** — passwordless sudo for keeper restart
- **Systemd services** — `opencode-unlimited-keeper.service` (root), `opencode-unlimited-guard.service` (user)

## After install (full install)

**Close and reopen your terminal** (for PATH changes to take effect), then:

```bash
opencode                          # daily use
opencode-unlimited-hop      # force fresh identity
opencode-unlimited-doctor    # health check
```

## How it works (full install)

The lane shim (`~/.local/bin/opencode`) wraps the real opencode binary and:
- Pins opencode.ai to a random IPv6 edge from the DNS pool
- Forces requests through WARP (port 40000)
- Every launch = fresh `(edge, /64)` combo

The zen-guard service watches opencode's log for quota hits and:
- Restarts WARP for a fresh IPv6 `/64`
- Clears the limit banner
- Sends "continue" to the chat automatically

## Troubleshooting

**WARP keeps disconnecting/reconnecting:**
- This is normal when zen-guard is rotating IPs
- Should only happen when you hit the free limit, not constantly

**Sudoers error during install:**
- The script fixes this automatically by recreating `/etc/sudoers.d/opencode-unlimited`

**Services not running:**
```bash
sudo systemctl restart opencode-unlimited-keeper.service
systemctl --user restart opencode-unlimited-guard.service
```

**Egress not Cloudflare:**
```bash
opencode-unlimited-doctor
```

## Uninstall

To remove openhop (full install with lane shim):
```bash
cd ~/.local/share/opencode-unlimited
bash uninstall.sh
```

To remove WARP:
```bash
sudo apt remove cloudflare-warp
sudo rm /etc/apt/sources.list.d/cloudflare-client.list
sudo rm /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
```

If you installed with `--account` (account mode):
- Nothing was installed — no cleanup needed

## License

This installer script is licensed under the MIT License (see [LICENSE](LICENSE)).

openhop itself is licensed under the MIT License:
- Copyright (c) 2026 Avatar (ShadowySphinX)
- Modifications Copyright (c) 2026 openhop (https://openhop.cfd)

This script downloads openhop from the official source and does not redistribute their code.
All openhop-related functionality is provided by the openhop project itself.

## Switching modes

After installation, you can switch between modes using the toggle script:

```bash
cd ~/Projects/v1/openhop-setup
chmod +x toggle.sh
./toggle.sh unlimited   # enable routing (free tier)
./toggle.sh account     # disable routing (paid account)
```

**What toggle.sh does:**

`./toggle.sh unlimited`:
- Installs WARP if missing
- Installs openhop if missing
- Starts systemd services
- Restores lane shim
- Enables automatic quota rotation

`./toggle.sh account`:
- Stops systemd services
- Restores original opencode binary
- Disables lane shim
- WARP remains installed (for quick switch back)
- opencode uses your normal network with your account

This lets you switch between free-tier unlimited mode and paid account mode without reinstalling.
