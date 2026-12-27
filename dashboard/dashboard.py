#!/usr/bin/env python3
"""
openhop CLI Dashboard - Sci-Fi Edition
Real-time monitoring for openhop setup across Windows, Linux, and macOS.
Cyberpunk/futuristic aesthetic theme.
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

# Sci-Fi Color Palette
COLORS = {
    'cyan': '\033[38;5;51m',      # Bright cyan
    'magenta': '\033[38;5;201m',  # Bright magenta
    'purple': '\033[38;5;141m',   # Purple
    'blue': '\033[38;5;33m',      # Deep blue
    'green': '\033[38;5;46m',     # Neon green
    'red': '\033[38;5;196m',      # Bright red
    'yellow': '\033[38;5;226m',   # Bright yellow
    'white': '\033[38;5;255m',    # White
    'gray': '\033[38;5;245m',     # Gray
    'dark': '\033[38;5;236m',     # Dark gray
    'reset': '\033[0m',
    'bold': '\033[1m',
    'dim': '\033[2m',
    'blink': '\033[5m',
}

RESET = COLORS['reset']

# Sci-Fi box characters
BOX_CHARS = {
    'tl': '╔', 'tr': '╗', 'bl': '╚', 'br': '╝',
    'h': '═', 'v': '║',
    'stl': '┌', 'str': '┐', 'sbl': '└', 'sbr': '┘',
    'sh': '─', 'sv': '│',
    'dtl': '╒', 'dtr': '╕', 'dbl': '╘', 'dbr': '╛',
    'dh': '╤', 'dv': '╥',
}

def color(text, color_name):
    return f"{COLORS.get(color_name, '')}{text}{RESET}"

def bold(text):
    return f"{COLORS['bold']}{text}{RESET}"

def dim(text):
    return f"{COLORS['dim']}{text}{RESET}"

def glow(text, color_name='cyan'):
    return f"{COLORS['bold']}{COLORS.get(color_name, '')}{text}{RESET}"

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
        self.refresh_interval = 2  # seconds
        self.frame_count = 0  # For animations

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

    def draw_scanline(self):
        """Draw a subtle scanline effect"""
        if self.frame_count % 4 == 0:
            return color('█' * 80, 'dark')
        return ''

    def draw_header(self):
        """Draw sci-fi header"""
        pulse_char = '◉' if self.frame_count % 4 < 2 else '○'
        time_str = datetime.now().strftime('%H:%M:%S')
        date_str = datetime.now().strftime('%Y-%m-%d')
        platform_str = glow(self.platform.upper(), 'cyan')
        mode_str = glow(self.mode.upper(), 'green' if self.mode == 'unlimited' else 'yellow')
        
        header = f"""
{color('╔' + '═' * 78 + '╗', 'cyan')}
{color('║', 'cyan')} {glow('◈ OPENHOP DASHBOARD ◈', 'cyan')}{' ' * 58}{color('║', 'cyan')}
{color('║', 'cyan')} {dim('─' * 78)}{color('║', 'cyan')}
{color('║', 'cyan')} {color('SYSTEM', 'magenta')} {dim('├')} Platform: {platform_str:{' ' * 58}{color('║', 'cyan')}
{color('║', 'cyan')} {color('STATUS', 'magenta')} {dim('├')} Mode: {mode_str:{' ' * 63}{color('║', 'cyan')}
{color('║', 'cyan')} {color('CHRONO', 'magenta')} {dim('├')} Time: {color(time_str, 'cyan')}{color('│', 'cyan')} {color(date_str, 'gray'):{' ' * 54}{color('║', 'cyan')}
{color('║', 'cyan')} {color('SIGNAL', 'magenta')} {dim('├')} {pulse_char} CONNECTED{' ' * 65}{color('║', 'cyan')}
{color('╚' + '═' * 78 + '╝', 'cyan')}
"""
        return header

    def draw_warp_status(self):
        """Draw WARP status with sci-fi style"""
        warp_color = 'green' if self.warp_status == 'connected' else 'red' if self.warp_status == 'disconnected' else 'yellow'
        status_icon = '●' if self.warp_status == 'connected' else '○' if self.warp_status == 'disconnected' else '?'
        
        status = f"""
{color('┌─ [' + 'WARP LINK' + '] ─────────────────────────────────────────────────────', 'blue')}
{color('│', 'blue')} {dim('├')} STATUS: {glow(status_icon + ' ' + self.warp_status.upper(), warp_color):{' ' * 58}{color('│', 'blue')}
{color('│', 'blue')} {dim('├')} EGRESS: {color(self.egress_ip, 'cyan'):{' ' * 58}{color('│', 'blue')}
{color('│', 'blue')} {dim('├')} {'━' * 68}{color('│', 'blue')}
{color('│', 'blue')} {dim('├')} {color('UPTIME', 'gray')}: {color('ACTIVE', 'green'):{' ' * 60}{color('│', 'blue')}
{color('└' + '─' * 76 + '┘', 'blue')}
"""
        return status

    def draw_services(self):
        """Draw services with sci-fi style"""
        services = f"""
{color('┌─ [' + 'SERVICES' + '] ────────────────────────────────────────────────────', 'purple')}
"""
        
        for name, status in self.service_status.items():
            status_color = 'green' if status in ['running', 'active'] else 'red' if status in ['stopped', 'inactive'] else 'yellow'
            status_icon = '●' if status in ['running', 'active'] else '○' if status in ['stopped', 'inactive'] else '?'
            
            services += f"{color('│', 'purple')} {dim('├')} {color(name.upper(), 'magenta')}: {glow(status_icon + ' ' + status.upper(), status_color):{' ' * 52}{color('│', 'purple')}\n"
        
        services += f"{color('└' + '─' * 76 + '┘', 'purple')}"
        return services

    def draw_stats(self):
        """Draw statistics with progress bars"""
        rotation_bar = '█' * min(self.rotation_count, 20) + '░' * max(0, 20 - self.rotation_count)
        
        stats = f"""
{color('┌─ [' + 'TELEMETRY' + '] ───────────────────────────────────────────────────', 'magenta')}
{color('│', 'magenta')} {dim('├')} ROTATIONS: {color(str(self.rotation_count), 'cyan'):{' ' * 58}{color('│', 'magenta')}
{color('│', 'magenta')} {dim('├')} {color(rotation_bar, 'green')}{color('│', 'magenta')}
{color('│', 'magenta')} {dim('├')} LAST QUOTA: {color(self.last_quota_hit[:45] if self.last_quota_hit else 'NONE', 'yellow'):{' ' * 30}{color('│', 'magenta')}
{color('└' + '─' * 76 + '┘', 'magenta')}
"""
        return stats

    def draw_controls(self):
        """Draw controls with sci-fi style"""
        controls = f"""
{color('┌─ [' + 'COMMAND INTERFACE' + '] ────────────────────────────────────────', 'green')}
{color('│', 'green')} {dim('├')} {color('[H]', 'cyan')} HOP     {dim('│')} {color('[D]', 'cyan')} DIAGNOSTIC {dim('│')} {color('[T]', 'cyan')} TOGGLE MODE{color('│', 'green')}
{color('│', 'green')} {dim('├')} {color('[C]', 'cyan')} CONNECT {dim('│')} {color('[S]', 'cyan')} DISCONNECT{dim('│')} {color('[R]', 'cyan')} REFRESH{color('│', 'green')}
{color('│', 'green')} {dim('├')} {color('[1]', 'cyan')} START SV{dim('│')} {color('[0]', 'cyan')} STOP SV    {dim('│')} {color('[?]', 'cyan')} HELP{color('│', 'green')}
{color('│', 'green')} {dim('├')} {color('[Q]', 'cyan')} QUIT{color('│', 'green')}
{color('└' + '─' * 76 + '┘', 'green')}
"""
        return controls

    def draw(self):
        """Draw entire dashboard"""
        output = self.draw_header()
        output += self.draw_warp_status()
        output += self.draw_services()
        output += self.draw_stats()
        output += self.draw_controls()
        
        # Add scanline effect
        output += f"\n{self.draw_scanline()}"
        
        print(self.term.clear)
        print(output)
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
        """Show sci-fi help"""
        help_text = f"""
{glow('╔' + '═' * 78 + '╗', 'cyan')}
{color('║', 'cyan')} {glow('◈ COMMAND MANUAL ◈', 'cyan')}{' ' * 60}{color('║', 'cyan')}
{color('╚' + '═' * 78 + '╝', 'cyan')}

{color('━' * 80, 'gray')}

{glow('◦ CONTROLS:', 'magenta')}
  {color('[H]', 'cyan')} HOP         {dim('─')} Force identity rotation
  {color('[D]', 'cyan')} DIAGNOSTIC  {dim('─')} Run system health check
  {color('[T]', 'cyan')} TOGGLE      {dim('─'} Switch operation mode
  {color('[C]', 'cyan')} CONNECT     {dim('─'} Start Cloudflare WARP
  {color('[S]', 'cyan')} DISCONNECT  {dim('─'} Stop Cloudflare WARP
  {color('[1]', 'cyan')} START SV    {dim('─'} Start openhop services (auto-rotation)
  {color('[0]', 'cyan')} STOP SV     {dim('─'} Stop openhop services (disable auto)
  {color('[R]', 'cyan')} REFRESH     {dim('─'} Update telemetry
  {color('[Q]', 'cyan')} QUIT        {dim('─'} Terminate session
  {color('[?]', 'cyan')} HELP        {dim('─'} Display this manual

{color('━' * 80, 'gray')}

{glow('◦ STATUS INDICATORS:', 'magenta')}
  {color('●', 'green')} {color('CONNECTED', 'green')}    {dim('─')} System operational
  {color('○', 'red')} {color('DISCONNECTED', 'red')} {dim('─'} Link inactive
  {color('?', 'yellow')} {color('UNKNOWN', 'yellow')}     {dim('─'} Status undetermined

{color('━' * 80, 'gray')}

{glow('◦ OPERATION MODES:', 'magenta')}
  {color('UNLIMITED', 'green')}  {dim('─')} WARP + auto-rotation protocol
  {color('ACCOUNT', 'yellow')}   {dim('─'} Direct connection matrix

{color('━' * 80, 'gray')}

{glow('◦ SERVICE CONTROL:', 'magenta')}
  {color('STOP SV', 'red')} {dim('─')} Disables automatic quota rotation and continuation
  {color('START SV', 'green')} {dim('─'} Enables automatic quota rotation
  {dim('Use STOP SV when you want to control OpenCode manually')}

{color('━' * 80, 'gray')}

{dim('Press any key to return to dashboard...')}
"""
        print(self.term.clear)
        print(help_text)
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
                
                self.refresh()
                self.draw()
                
        except KeyboardInterrupt:
            self.running = False
        finally:
            print(self.term.exit_fullscreen)
            print(f"\n{color('◈ SESSION TERMINATED ◈', 'cyan')}\n")

def main():
    """Main entry point"""
    dashboard = Dashboard()
    dashboard.run()

if __name__ == "__main__":
    main()
