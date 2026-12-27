# openhop automated setup

Automated installer for openhop on Debian/Ubuntu/Kali Linux.

## Options

### --no-lane (WARP-only mode)

Skip the lane shim installation. You get WARP's `/64` rotation but no edge pinning. Use this if:
- You don't want opencode wrapped in the lane shim
- You want to manage WARP manually with `HTTP_PROXY`
- You just want the WARP `/64` rotation without openhop's automation

With `--no-lane`:
- WARP is installed and running
- No lane shim is installed (`~/.local/bin/opencode` is untouched)
- Set `HTTP_PROXY=http://127.0.0.1:40000 HTTPS_PROXY=http://127.0.0.1:40000` manually
- No automatic quota detection or rotation

```bash
curl -fsSL https://raw.githubusercontent.com/<user>/<repo>/main/install.sh | bash -- --no-lane
```

## Installation modes

### Full install (default)

Installs WARP + openhop lane shim + systemd services. This is the complete setup:

- **WARP** — `/64` rotation via Cloudflare
- **Lane shim** — edge pinning + automatic quota detection
- **Systemd services** — keeper (manages WARP) + guard (watches for quota, auto-rotates)

Run:
```bash
curl -fsSL https://raw.githubusercontent.com/<user>/<repo>/main/install.sh | bash
```

### WARP-only mode (--no-lane)

Installs WARP only, skips the lane shim. You get:

- **WARP** — `/64` rotation
- **No edge pinning** — DNS round-robin as normal
- **No automatic rotation** — you manage when to switch IPs
- **No systemd services** — WARP runs normally via Cloudflare One Client

Run:
```bash
curl -fsSL https://raw.githubusercontent.com/<user>/<repo>/main/install.sh | bash -- --no-lane
```

Then use WARP manually:
```bash
export HTTP_PROXY=http://127.0.1:40000 HTTPS_PROXY=http://127.0.1:40000
opencode
```

**Which to choose?**
- **Full install** — "set and forget", automatic everything
- **WARP-only** — more control, manual rotation, no automation

## Requirements

- Linux with systemd (Debian/Ubuntu/Kali/Arch/openSUSE)
- Python 3
- curl
- `/dev/net/tun` (TUN device — for WARP)
- sudo access (for system-level changes)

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

If you installed with `--no-lane` (WARP-only mode):
- Just remove WARP as above — no lane shim was installed
- No systemd services to remove

## License

MIT — openhop is open source. This installer script is a simplified wrapper around the official openhop installer from https://openhop.cfd.
