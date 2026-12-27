# openhop automated setup

Automated installer for openhop on Debian/Ubuntu/Kali Linux.

## What this does

This script automates the full openhop installation:

1. **Installs Cloudflare WARP** — adds repository, installs package
2. **Downloads openhop source** — from official openhop.cfd
3. **Runs openhop installer** — sets up systemd services, lane shim
4. **Fixes sudoers** — configures passwordless sudo for keeper restart
5. **Restarts zen-guard** — so it picks up the sudoers fix
6. **Verifies** — checks WARP, services, egress IP, lane shim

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

## What gets installed

- **Cloudflare WARP** (`/usr/bin/warp-cli`) — in local proxy mode (port 40000)
- **openhop** — systemd services (keeper + guard), lane shim (`~/.local/bin/opencode`)
- **Sudoers config** — passwordless sudo for keeper restart
- **Systemd services** — `opencode-unlimited-keeper.service` (root), `opencode-unlimited-guard.service` (user)

## After install

**Close and reopen your terminal** (for PATH changes to take effect), then:

```bash
opencode                          # daily use
opencode-unlimited-hop      # force fresh identity
opencode-unlimited-doctor    # health check
```

## How it works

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

To remove openhop:
```bash
cd ~/.local/share/opencode-unlimited
bash uninstall.sh
```

Then remove WARP:
```bash
sudo apt remove cloudflare-warp
sudo rm /etc/apt/sources.list.d/cloudflare-client.list
sudo rm /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
```

## License

MIT — openhop is open source. This installer script is a simplified wrapper around the official openhop installer from https://openhop.cfd.
