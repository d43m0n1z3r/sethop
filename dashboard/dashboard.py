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

def color(text, color_name):
    return COLORS.get(color_name, '') + text + RESET

def bold(text):
    return COLORS['bold'] + text + RESET

def dim(text):
    return COLORS['dim'] + text + RESET

def glow(text, color_name='cyan'):
    return COLORS['bold'] + COLORS.get(color_name, '') + text + RESET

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
        self.width = 78  # Dashboard width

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
            return color('█' * self.width, 'dark')
        return ''

    def draw_header(self):
        """Draw sci-fi header"""
        pulse_char = '◉' if self.frame_count % 4 < 2 else '○'
        time_str = datetime.now().strftime('%H:%M:%S')
        date_str = datetime.now().strftime('%Y-%m-%d')
        platform_str = self.platform.upper()
        mode_str = self.mode.upper()
        
        # Pre-color all the things
        title = glow('◈ OPENHOP DASHBOARD ◈', 'cyan')
        system_label = color('SYSTEM', 'magenta')
        status_label = color('STATUS', 'magenta')
        chrono_label = color('CHRONO', 'magenta')
        signal_label = color('SIGNAL', 'magenta')
        platform_colored = glow(platform_str, 'cyan')
        mode_colored = glow(mode_str, 'green' if self.mode == 'unlimited' else 'yellow')
        time_colored = color(time_str, 'cyan')
        date_colored = color(date_str, 'gray')
        pipe_colored = color('│', 'cyan')
        dim_pipe = dim('├')
        
        # Build header lines
        w = self.width
        header_lines = [
            color('╔' + '═' * w + '╗', 'cyan'),
            color('║', 'cyan') + " " + title + " " * (w - len(title) - 2) + color('║', 'cyan'),
            color('║', 'cyan') + " " + dim('─' * w) + color('║', 'cyan'),
        ]
        
        # System row
        system_row = system_label + " " + dim_pipe + " Platform: " + platform_colored
        header_lines.append(color('║', 'cyan') + " " + system_row + " " * (w - len(system_row) - 2) + color('║', 'cyan'))
        
        # Status row
        status_row = status_label + " " + dim_pipe + " Mode: " + mode_colored
        header_lines.append(color('║', 'cyan') + " " + status_row + " " * (w - len(status_row) - 2) + color('║', 'cyan'))
        
        # Chrono row
        chrono_row = chrono_label + " " + dim_pipe + " Time: " + time_colored + pipe_colored + " " + date_colored
        header_lines.append(color('║', 'cyan') + " " + chrono_row + " " * (w - len(chrono_row) - 2) + color('║', 'cyan'))
        
        # Signal row
        signal_row = signal_label + " " + dim_pipe + " " + pulse_char + " CONNECTED"
        header_lines.append(color('║', 'cyan') + " " + signal_row + " " * (w - len(signal_row) - 2) + color('║', 'cyan'))
        
        header_lines.append(color('╚' + '═' * w + '╝', 'cyan'))
        
        return "\n".join(header_lines)

    def draw_warp_status(self):
        """Draw WARP status with sci-fi style"""
        warp_color = 'green' if self.warp_status == 'connected' else 'red' if self.warp_status == 'disconnected' else 'yellow'
        status_icon = '●' if self.warp_status == 'connected' else '○' if self.warp_status == 'disconnected' else '?'
        
        w = self.width
        box_top = color('┌─ [' + 'WARP LINK' + '] ' + '─' * (w - 20), 'blue')
        box_bottom = color('└' + '─' * w + '┘', 'blue')
        box_blue = color('│', 'blue')
        dim_pipe = dim('├')
        
        status_text = glow(status_icon + ' ' + self.warp_status.upper(), warp_color)
        egress_text = color(self.egress_ip, 'cyan')
        line = dim('━' * (w - 12))
        uptime_label = color('UPTIME', 'gray')
        uptime_value = color('ACTIVE', 'green')
        
        # Build lines
        status_lines = [box_top]
        
        status_row = "STATUS: " + status_text
        status_lines.append(box_blue + " " + dim_pipe + " " + status_row + " " * (w - len(status_row) - 6) + box_blue)
        
        egress_row = "EGRESS: " + egress_text
        status_lines.append(box_blue + " " + dim_pipe + " " + egress_row + " " * (w - len(egress_row) - 6) + box_blue)
        
        status_lines.append(box_blue + " " + dim_pipe + " " + line + box_blue)
        
        uptime_row = uptime_label + ": " + uptime_value
        status_lines.append(box_blue + " " + dim_pipe + " " + uptime_row + " " * (w - len(uptime_row) - 6) + box_blue)
        
        status_lines.append(box_bottom)
        
        return "\n".join(status_lines)

    def draw_services(self):
        """Draw services with sci-fi style"""
        w = self.width
        box_top = color('┌─ [' + 'SERVICES' + '] ' + '─' * (w - 18), 'purple')
        box_bottom = color('└' + '─' * w + '┘', 'purple')
        box_purple = color('│', 'purple')
        dim_pipe = dim('├')
        
        service_lines = [box_top]
        
        for name, status in self.service_status.items():
            status_color = 'green' if status in ['running', 'active'] else 'red' if status in ['stopped', 'inactive'] else 'yellow'
            status_icon = '●' if status in ['running', 'active'] else '○' if status in ['stopped', 'inactive'] else '?'
            
            name_label = color(name.upper(), 'magenta')
            status_text = glow(status_icon + ' ' + status.upper(), status_color)
            service_row = name_label + ": " + status_text
            
            service_lines.append(box_purple + " " + dim_pipe + " " + service_row + " " * (w - len(service_row) - 6) + box_purple)
        
        service_lines.append(box_bottom)
        return "\n".join(service_lines)

    def draw_stats(self):
        """Draw statistics with progress bars"""
        w = self.width
        rotation_bar = '█' * min(self.rotation_count, 20) + '░' * max(0, 20 - self.rotation_count)
        
        box_top = color('┌─ [' + 'TELEMETRY' + '] ' + '─' * (w - 20), 'magenta')
        box_bottom = color('└' + '─' * w + '┘', 'magenta')
        box_magenta = color('│', 'magenta')
        dim_pipe = dim('├')
        
        rotation_text = color(str(self.rotation_count), 'cyan')
        bar_colored = color(rotation_bar, 'green')
        quota_text = color(self.last_quota_hit[:45] if self.last_quota_hit else 'NONE', 'yellow')
        
        stats_lines = [box_top]
        
        rotation_row = "ROTATIONS: " + rotation_text
        stats_lines.append(box_magenta + " " + dim_pipe + " " + rotation_row + " " * (w - len(rotation_row) - 6) + box_magenta)
        
        stats_lines.append(box_magenta + " " + dim_pipe + " " + bar_colored + box_magenta)
        
        quota_row = "LAST QUOTA: " + quota_text
        stats_lines.append(box_magenta + " " + dim_pipe + " " + quota_row + " " * (w - len(quota_row) - 6) + box_magenta)
        
        stats_lines.append(box_bottom)
        return "\n".join(stats_lines)

    def draw_controls(self):
        """Draw controls with sci-fi style"""
        w = self.width
        box_top = color('┌─ [' + 'COMMAND INTERFACE' + '] ' + '─' * (w - 28), 'green')
        box_bottom = color('└' + '─' * w + '┘', 'green')
        box_green = color('│', 'green')
        dim_pipe = dim('├')
        
        h_key = color('[H]', 'cyan')
        d_key = color('[D]', 'cyan')
        t_key = color('[T]', 'cyan')
        c_key = color('[C]', 'cyan')
        s_key = color('[S]', 'cyan')
        r_key = color('[R]', 'cyan')
        one_key = color('[1]', 'cyan')
        zero_key = color('[0]', 'cyan')
        q_key = color('[Q]', 'cyan')
        help_key = color('[?]', 'cyan')
        
        control_lines = [box_top]
        
        # Row 1
        row1 = h_key + " HOP     " + dim_pipe + " " + d_key + " DIAGNOSTIC " + dim_pipe + " " + t_key + " TOGGLE MODE"
        control_lines.append(box_green + " " + dim_pipe + " " + row1 + " " * (w - len(row1) - 6) + box_green)
        
        # Row 2
        row2 = c_key + " CONNECT " + dim_pipe + " " + s_key + " DISCONNECT" + dim_pipe + " " + r_key + " REFRESH"
        control_lines.append(box_green + " " + dim_pipe + " " + row2 + " " * (w - len(row2) - 6) + box_green)
        
        # Row 3
        row3 = one_key + " START SV" + dim_pipe + " " + zero_key + " STOP SV    " + dim_pipe + " " + help_key + " HELP"
        control_lines.append(box_green + " " + dim_pipe + " " + row3 + " " * (w - len(row3) - 6) + box_green)
        
        # Row 4
        row4 = q_key + " QUIT"
        control_lines.append(box_green + " " + dim_pipe + " " + row4 + " " * (w - len(row4) - 6) + box_green)
        
        control_lines.append(box_bottom)
        return "\n".join(control_lines)

    def draw(self):
        """Draw entire dashboard"""
        output = self.draw_header() + "\n"
        output += self.draw_warp_status() + "\n"
        output += self.draw_services() + "\n"
        output += self.draw_stats() + "\n"
        output += self.draw_controls() + "\n"
        output += self.draw_scanline()
        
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
        print(self.term.clear)
        
        box_top = glow('╔' + '═' * self.width + '╗', 'cyan')
        box_cyan = color('║', 'cyan')
        box_bottom = color('╚' + '═' * self.width + '╝', 'cyan')
        title = glow('◈ COMMAND MANUAL ◈', 'cyan')
        divider = color('━' * self.width, 'gray')
        
        h_key = color('[H]', 'cyan')
        d_key = color('[D]', 'cyan')
        t_key = color('[T]', 'cyan')
        c_key = color('[C]', 'cyan')
        s_key = color('[S]', 'cyan')
        one_key = color('[1]', 'cyan')
        zero_key = color('[0]', 'cyan')
        r_key = color('[R]', 'cyan')
        q_key = color('[Q]', 'cyan')
        help_key = color('[?]', 'cyan')
        
        help_lines = [
            box_top,
            box_cyan + " " + title + " " * (self.width - len(title) - 2) + box_cyan,
            box_bottom,
            "",
            divider,
            "",
            glow('◦ CONTROLS:', 'magenta'),
            "  " + h_key + " HOP         " + dim('─') + " Force identity rotation",
            "  " + d_key + " DIAGNOSTIC  " + dim('─') + " Run system health check",
            "  " + t_key + " TOGGLE      " + dim('─') + " Switch operation mode",
            "  " + c_key + " CONNECT     " + dim('─') + " Start Cloudflare WARP",
            "  " + s_key + " DISCONNECT  " + dim('─') + " Stop Cloudflare WARP",
            "  " + one_key + " START SV    " + dim('─') + " Start openhop services (auto-rotation)",
            "  " + zero_key + " STOP SV     " + dim('─') + " Stop openhop services (disable auto)",
            "  " + r_key + " REFRESH     " + dim('─') + " Update telemetry",
            "  " + q_key + " QUIT        " + dim('─') + " Terminate session",
            "  " + help_key + " HELP        " + dim('─') + " Display this manual",
            "",
            divider,
            "",
            glow('◦ STATUS INDICATORS:', 'magenta'),
            "  " + color('●', 'green') + " " + color('CONNECTED', 'green') + "    " + dim('─') + " System operational",
            "  " + color('○', 'red') + " " + color('DISCONNECTED', 'red') + " " + dim('─') + " Link inactive",
            "  " + color('?', 'yellow') + " " + color('UNKNOWN', 'yellow') + "     " + dim('─') + " Status undetermined",
            "",
            divider,
            "",
            glow('◦ OPERATION MODES:', 'magenta'),
            "  " + color('UNLIMITED', 'green') + "  " + dim('─') + " WARP + auto-rotation protocol",
            "  " + color('ACCOUNT', 'yellow') + "   " + dim('─') + " Direct connection matrix",
            "",
            divider,
            "",
            glow('◦ SERVICE CONTROL:', 'magenta'),
            "  " + color('STOP SV', 'red') + " " + dim('─') + " Disables automatic quota rotation and continuation",
            "  " + color('START SV', 'green') + " " + dim('─') + " Enables automatic quota rotation",
            "  " + dim('Use STOP SV when you want to control OpenCode manually'),
            "",
            divider,
            "",
            dim('Press any key to return to dashboard...'),
        ]
        
        print("\n".join(help_lines))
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
                    elif key in ['up', 'down', 'left', 'right']:
                        # Ignore arrow keys and other navigation keys
                        pass
                
                self.refresh()
                self.draw()
                
        except KeyboardInterrupt:
            self.running = False
        finally:
            print(self.term.exit_fullscreen)
            print("\n" + color('◈ SESSION TERMINATED ◈', 'cyan') + "\n")

def main():
    """Main entry point"""
    dashboard = Dashboard()
    dashboard.run()

if __name__ == "__main__":
    main()
