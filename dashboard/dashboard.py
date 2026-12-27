#!/usr/bin/env python3
"""
openhop CLI Dashboard - Responsive Design Edition
Real-time monitoring for openhop setup across Windows, Linux, and macOS.
Clean, responsive design with keyboard navigation.
"""

import os
import sys
import json
import time
import subprocess
import re
from datetime import datetime
from pathlib import Path

try:
    from blessed import Terminal
except ImportError:
    print("Installing blessed for dashboard...")
    installed = False
    
    # Try system package manager first (Kali/Debian)
    try:
        if sys.platform.startswith('linux'):
            subprocess.check_call(["sudo", "apt", "install", "-y", "python3-blessed"])
            installed = True
    except:
        pass
    
    # Try pipx if system package failed
    if not installed:
        try:
            subprocess.check_call([sys.executable, "-m", "pipx", "install", "blessed"])
            installed = True
        except:
            pass
    
    # Fall back to pip with --break-system-packages
    if not installed:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--break-system-packages", "blessed"])
    
    from blessed import Terminal

# Clean Color Palette
COLORS = {
    'green': '\033[38;5;46m',
    'red': '\033[38;5;196m',
    'yellow': '\033[38;5;226m',
    'blue': '\033[38;5;33m',
    'cyan': '\033[38;5;51m',
    'white': '\033[38;5;255m',
    'gray': '\033[38;5;245m',
    'dark': '\033[38;5;236m',
    'reset': '\033[0m',
    'bold': '\033[1m',
    'dim': '\033[2m',
}

RESET = COLORS['reset']

def color(text, color_name):
    return COLORS.get(color_name, '') + text + RESET

def bold(text):
    return COLORS['bold'] + text + RESET

def dim(text):
    return COLORS['dim'] + text + RESET

def strip_ansi(text):
    """Remove ANSI color codes for length calculation"""
    import re
    ansi_escape = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')
    return ansi_escape.sub('', text)

class Dashboard:
    def __init__(self):
        self.term = Terminal()
        self.mode = "unknown"
        self.warp_status = "unknown"
        self.egress_ip = "unknown"
        self.rotation_count = 0
        self.last_quota_hit = None
        self.service_status = {}
        self.running = True
        self.refresh_interval = 2
        self.frame_count = 0
        self.width = min(78, self.term.width - 4) if self.term.width > 82 else 76
        self.height = min(30, self.term.height - 2) if self.term.height > 32 else 28

        # Detect platform
        self.platform = self.detect_platform()
        self.setup_paths()

    def detect_platform(self):
        if sys.platform == "win32":
            return "windows"
        elif sys.platform == "darwin":
            return "macos"
        else:
            return "linux"

    def setup_paths(self):
        """Setup platform-specific paths"""
        if self.platform == "windows":
            self.opencode_log = Path(os.environ.get('LOCALAPPDATA', '')) / "openhop" / "logs"
            self.warp_cli = Path(os.environ.get('LOCALAPPDATA', '')) / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe"
            self.openhop_exe = Path(os.environ.get('LOCALAPPDATA', '')) / "openhop-setup" / "openhop.exe"
        else:
            self.opencode_log = Path.home() / ".local" / "share" / "opencode" / "log" / "opencode.log"
            self.warp_cli = Path("/usr/bin/warp-cli")
            self.openhop_shim = Path.home() / ".local" / "bin" / "opencode"

    def check_mode(self):
        """Check current mode (unlimited/account)"""
        if self.platform == "windows":
            if self.openhop_exe.exists():
                try:
                    result = subprocess.run(["tasklist", "/FI", "IMAGENAME eq openhop.exe"], 
                                          capture_output=True, text=True)
                    if "openhop.exe" in result.stdout:
                        self.mode = "unlimited"
                        return
                except:
                    pass
            self.mode = "account"
        else:
            if self.openhop_shim.exists():
                try:
                    with open(self.openhop_shim, 'r') as f:
                        content = f.read()
                        if "openhop" in content or "lane" in content:
                            self.mode = "unlimited"
                            return
                except:
                    pass
            self.mode = "account"

    def check_warp_status(self):
        """Check WARP connection status"""
        try:
            if self.platform == "windows":
                if self.warp_cli.exists():
                    result = subprocess.run([str(self.warp_cli), "status"], 
                                          capture_output=True, text=True, timeout=5)
                    if "Connected" in result.stdout:
                        self.warp_status = "connected"
                        match = re.search(r'(\d+\.\d+\.\d+\.\d+)', result.stdout)
                        if match:
                            self.egress_ip = match.group(1)
                    else:
                        self.warp_status = "disconnected"
                else:
                    self.warp_status = "not installed"
            else:
                if self.warp_cli.exists():
                    result = subprocess.run(["warp-cli", "status"], 
                                          capture_output=True, text=True, timeout=5)
                    if "Connected" in result.stdout:
                        self.warp_status = "connected"
                        match = re.search(r'(\d+\.\d+\.\d+\.\d+)', result.stdout)
                        if match:
                            self.egress_ip = match.group(1)
                    else:
                        self.warp_status = "disconnected"
                else:
                    self.warp_status = "not installed"
        except Exception as e:
            self.warp_status = "error"
            self.egress_ip = "error"

    def check_services(self):
        """Check service status"""
        if self.platform == "windows":
            try:
                result = subprocess.run(["tasklist", "/FI", "IMAGENAME eq openhop.exe"],
                                      capture_output=True, text=True)
                self.service_status['openhop'] = "running" if "openhop.exe" in result.stdout else "stopped"
            except:
                self.service_status['openhop'] = "unknown"
        elif self.platform == "linux":
            try:
                result = subprocess.run(["systemctl", "--user", "is-active", "opencode-unlimited-guard.service"],
                                      capture_output=True, text=True)
                self.service_status['guard'] = result.stdout.strip()
            except:
                self.service_status['guard'] = "unknown"
            
            try:
                result = subprocess.run(["sudo", "systemctl", "is-active", "opencode-unlimited-keeper.service"],
                                      capture_output=True, text=True)
                self.service_status['keeper'] = result.stdout.strip()
            except:
                self.service_status['keeper'] = "unknown"
        elif self.platform == "macos":
            try:
                result = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
                self.service_status['launchd'] = "running" if "opencode" in result.stdout else "stopped"
            except:
                self.service_status['launchd'] = "unknown"

    def check_quota_hits(self):
        """Check OpenCode log for quota hits"""
        if not self.opencode_log.exists():
            return

        try:
            log_file = self.opencode_log / "opencode.log" if self.opencode_log.is_dir() else self.opencode_log
            if not log_file.exists():
                return

            result = subprocess.run(["tail", "-n", "100", str(log_file)],
                                  capture_output=True, text=True)
            
            lines = result.stdout.split('\n')
            quota_lines = [line for line in lines if "free usage limit" in line.lower() or "quota" in line.lower()]
            
            if quota_lines:
                self.last_quota_hit = quota_lines[-1].strip()
        except Exception as e:
            pass

    def draw_status_bar(self):
        """Draw status bar at top"""
        status = f"{color('●', 'green')} {self.mode.upper()} {color('|', 'gray')} {self.platform.upper()} {color('|', 'gray')} {datetime.now().strftime('%H:%M:%S')}"
        return color(status, 'white')

    def draw_warp_panel(self):
        """Draw WARP status panel"""
        warp_color = 'green' if self.warp_status == 'connected' else 'red' if self.warp_status == 'disconnected' else 'yellow'
        status_icon = '●' if self.warp_status == 'connected' else '○' if self.warp_status == 'disconnected' else '?'
        
        panel_lines = []
        panel_lines.append("WARP LINK")
        panel_lines.append("")
        panel_lines.append(f"Status: {color(status_icon + ' ' + self.warp_status.upper(), warp_color)}")
        panel_lines.append(f"Egress: {color(self.egress_ip, 'cyan')}")
        panel_lines.append("")
        panel_lines.append(f"Uptime: {color('Active', 'green')}")
        
        return panel_lines

    def draw_services_panel(self):
        """Draw services panel"""
        panel_lines = []
        panel_lines.append("SERVICES")
        panel_lines.append("")
        
        for name, status in self.service_status.items():
            status_color = 'green' if status in ['running', 'active'] else 'red' if status in ['stopped', 'inactive'] else 'yellow'
            status_icon = '●' if status in ['running', 'active'] else '○' if status in ['stopped', 'inactive'] else '?'
            panel_lines.append(f"{name.upper()}: {color(status_icon + ' ' + status.upper(), status_color)}")
        
        return panel_lines

    def draw_telemetry_panel(self):
        """Draw telemetry panel"""
        panel_lines = []
        panel_lines.append("TELEMETRY")
        panel_lines.append("")
        panel_lines.append(f"Rotations: {color(str(self.rotation_count), 'cyan')}")
        panel_lines.append("")
        
        # Progress bar
        bar_width = 20
        filled = min(self.rotation_count, bar_width)
        bar = '█' * filled + '░' * (bar_width - filled)
        panel_lines.append(color(bar, 'green'))
        
        panel_lines.append("")
        quota_text = self.last_quota_hit[:40] if self.last_quota_hit else 'NONE'
        panel_lines.append(f"Last quota: {color(quota_text, 'yellow')}")
        
        return panel_lines

    def draw_controls_panel(self):
        """Draw controls panel"""
        panel_lines = []
        panel_lines.append("COMMANDS")
        panel_lines.append("")
        
        controls = [
            ('[H]', 'Hop'),
            ('[D]', 'Doctor'),
            ('[T]', 'Toggle'),
            ('[C]', 'Connect'),
            ('[S]', 'Disconnect'),
            ('[1]', 'Start SV'),
            ('[0]', 'Stop SV'),
            ('[R]', 'Refresh'),
            ('[?]', 'Help'),
            ('[Q]', 'Quit'),
        ]
        
        # Arrange in 2 columns
        for i in range(0, len(controls), 2):
            left = controls[i]
            right = controls[i + 1] if i + 1 < len(controls) else None
            
            left_text = f"{color(left[0], 'cyan')} {left[1]}"
            if right:
                right_text = f"{color(right[0], 'cyan')} {right[1]}"
                panel_lines.append(f"{left_text:<20} {right_text}")
            else:
                panel_lines.append(left_text)
        
        return panel_lines

    def draw_panel(self, panel_lines, width, title):
        """Draw a panel with border"""
        border_color = 'gray'
        panel_width = width
        content_width = panel_width - 4
        
        lines = []
        lines.append(color('┌' + '─' * (panel_width - 2) + '┐', border_color))
        
        # Title line - strip ANSI for length calculation
        title_plain = strip_ansi(title)
        title_padding = (content_width - len(title_plain)) // 2
        title_line = ' ' * title_padding + title + ' ' * (content_width - title_padding - len(title_plain))
        lines.append(color('│', border_color) + ' ' + title_line + ' ' + color('│', border_color))
        
        lines.append(color('├' + '─' * (panel_width - 2) + '┤', border_color))
        
        # Content lines
        for line in panel_lines:
            # Truncate if too long (strip ANSI for length check)
            line_plain = strip_ansi(line)
            if len(line_plain) > content_width:
                line = line[:content_width]
                line_plain = strip_ansi(line)
            padding = content_width - len(line_plain)
            lines.append(color('│', border_color) + ' ' + line + ' ' * padding + color('│', border_color))
        
        lines.append(color('└' + '─' * (panel_width - 2) + '┘', border_color))
        
        return lines

    def draw(self):
        """Draw entire dashboard"""
        print(self.term.clear)
        
        # Calculate panel widths
        panel_width = (self.width - 4) // 2
        panel_width2 = self.width - panel_width - 6
        
        # Status bar
        print(self.draw_status_bar())
        print()
        
        # Top row: WARP and Services
        warp_lines = self.draw_panel(self.draw_warp_panel(), panel_width, 'WARP LINK')
        services_lines = self.draw_panel(self.draw_services_panel(), panel_width2, 'SERVICES')
        
        # Bottom row: Telemetry and Controls
        telemetry_lines = self.draw_panel(self.draw_telemetry_panel(), panel_width, 'TELEMETRY')
        controls_lines = self.draw_panel(self.draw_controls_panel(), panel_width2, 'COMMANDS')
        
        # Print top row
        max_lines = max(len(warp_lines), len(services_lines))
        for i in range(max_lines):
            warp_line = warp_lines[i] if i < len(warp_lines) else ' ' * panel_width
            services_line = services_lines[i] if i < len(services_lines) else ' ' * panel_width2
            print(warp_line + '  ' + services_line)
        
        print()
        
        # Print bottom row
        max_lines2 = max(len(telemetry_lines), len(controls_lines))
        for i in range(max_lines2):
            telemetry_line = telemetry_lines[i] if i < len(telemetry_lines) else ' ' * panel_width
            controls_line = controls_lines[i] if i < len(controls_lines) else ' ' * panel_width2
            print(telemetry_line + '  ' + controls_line)
        
        print()
        print(dim('Controls: [H] Hop  [D] Doctor  [T] Toggle  [C] Connect  [S] Disconnect  [1] Start SV  [0] Stop SV  [R] Refresh  [?] Help  [Q] Quit'))
        
        self.frame_count += 1

    def refresh(self):
        """Refresh all data"""
        self.check_mode()
        self.check_warp_status()
        self.check_services()
        self.check_quota_hits()

    def hop(self):
        """Trigger a hop (new IP)"""
        if self.platform == "windows":
            if self.openhop_exe.exists():
                subprocess.run([str(self.openhop_exe), "--hop"])
        else:
            subprocess.run(["opencode-unlimited-hop"])
        self.rotation_count += 1

    def doctor(self):
        """Run health check"""
        if self.platform == "windows":
            if self.openhop_exe.exists():
                subprocess.run([str(self.openhop_exe), "--doctor"])
        else:
            subprocess.run(["opencode-unlimited-doctor"])

    def toggle_mode(self):
        """Toggle between unlimited and account mode"""
        if self.platform == "windows":
            new_mode = "account" if self.mode == "unlimited" else "unlimited"
            subprocess.run(["powershell", "-ExecutionPolicy", "Bypass", "-File", "toggle.ps1", new_mode])
        else:
            new_mode = "account" if self.mode == "unlimited" else "unlimited"
            subprocess.run(["./toggle.sh", new_mode])
        self.mode = new_mode

    def warp_connect(self):
        """Connect/start WARP"""
        try:
            if self.platform == "windows":
                if self.warp_cli.exists():
                    subprocess.run([str(self.warp_cli), "connect"], capture_output=True)
            else:
                if self.warp_cli.exists():
                    subprocess.run(["warp-cli", "connect"], capture_output=True)
        except Exception as e:
            pass

    def warp_disconnect(self):
        """Disconnect/stop WARP"""
        try:
            if self.platform == "windows":
                if self.warp_cli.exists():
                    subprocess.run([str(self.warp_cli), "disconnect"], capture_output=True)
            else:
                if self.warp_cli.exists():
                    subprocess.run(["warp-cli", "disconnect"], capture_output=True)
        except Exception as e:
            pass

    def stop_services(self):
        """Stop openhop services (guard/keeper)"""
        try:
            if self.platform == "windows":
                # Stop openhop process
                subprocess.run(["taskkill", "/F", "/IM", "openhop.exe"], capture_output=True)
            elif self.platform == "linux":
                # Stop systemd services
                subprocess.run(["systemctl", "--user", "stop", "opencode-unlimited-guard.service"], capture_output=True)
                subprocess.run(["sudo", "systemctl", "stop", "opencode-unlimited-keeper.service"], capture_output=True)
            elif self.platform == "macos":
                # Stop launchd agent
                subprocess.run(["launchctl", "unload", "~/Library/LaunchAgents/opencode-unlimited.plist"], capture_output=True, shell=True)
        except Exception as e:
            pass

    def start_services(self):
        """Start openhop services (guard/keeper)"""
        try:
            if self.platform == "windows":
                # Start openhop
                if self.openhop_exe.exists():
                    subprocess.run([str(self.openhop_exe), "--tray"], capture_output=True)
            elif self.platform == "linux":
                # Start systemd services
                subprocess.run(["sudo", "systemctl", "start", "opencode-unlimited-keeper.service"], capture_output=True)
                subprocess.run(["systemctl", "--user", "start", "opencode-unlimited-guard.service"], capture_output=True)
            elif self.platform == "macos":
                # Start launchd agent
                subprocess.run(["launchctl", "load", "~/Library/LaunchAgents/opencode-unlimited.plist"], capture_output=True, shell=True)
        except Exception as e:
            pass

    def show_help(self):
        """Show help"""
        print(self.term.clear)
        print()
        print(bold('openhop Dashboard Help'))
        print()
        print(bold('Controls:'))
        print(f"  {color('[H]', 'cyan')} Hop         - Force a new IP address")
        print(f"  {color('[D]', 'cyan')} Doctor      - Run health check")
        print(f"  {color('[T]', 'cyan')} Toggle      - Switch between unlimited/account mode")
        print(f"  {color('[C]', 'cyan')} Connect     - Start Cloudflare WARP")
        print(f"  {color('[S]', 'cyan')} Disconnect  - Stop Cloudflare WARP")
        print(f"  {color('[1]', 'cyan')} Start SV    - Start openhop services (auto-rotation)")
        print(f"  {color('[0]', 'cyan')} Stop SV     - Stop openhop services (disable auto)")
        print(f"  {color('[R]', 'cyan')} Refresh     - Manually refresh dashboard")
        print(f"  {color('[Q]', 'cyan')} Quit        - Exit dashboard")
        print(f"  {color('[?]', 'cyan')} Help        - Show this help")
        print()
        print(bold('Status Indicators:'))
        print(f"  {color('●', 'green')} CONNECTED     - System operational")
        print(f"  {color('○', 'red')} DISCONNECTED  - Link inactive")
        print(f"  {color('?', 'yellow')} UNKNOWN      - Status undetermined")
        print()
        print(bold('Modes:'))
        print(f"  {color('UNLIMITED', 'green')}  - WARP + auto-rotation protocol")
        print(f"  {color('ACCOUNT', 'yellow')}   - Direct connection matrix")
        print()
        print(dim('Press any key to continue...'))
        self.term.inkey()

    def run(self):
        """Main dashboard loop"""
        print(self.term.enter_fullscreen)
        
        try:
            self.refresh()
            self.draw()
            
            while self.running:
                with self.term.cbreak():
                    key = self.term.inkey(timeout=self.refresh_interval)
                
                if key:
                    key = key.lower()
                    if key == 'q':
                        self.running = False
                    elif key == 'h':
                        self.hop()
                    elif key == 'd':
                        self.doctor()
                    elif key == 't':
                        self.toggle_mode()
                    elif key == 'c':
                        self.warp_connect()
                    elif key == 's':
                        self.warp_disconnect()
                    elif key == '1':
                        self.start_services()
                    elif key == '0':
                        self.stop_services()
                    elif key == 'r':
                        self.refresh()
                    elif key == '?':
                        self.show_help()
                        self.refresh()
                    elif key in ['up', 'down', 'left', 'right', 'pgup', 'pgdn', 'home', 'end']:
                        # Ignore navigation keys
                        pass
                
                self.refresh()
                self.draw()
                
        except KeyboardInterrupt:
            self.running = False
        finally:
            print(self.term.exit_fullscreen)
            print("\n" + color('Dashboard closed.', 'green') + "\n")

def main():
    """Main entry point"""
    dashboard = Dashboard()
    dashboard.run()

if __name__ == "__main__":
    main()
