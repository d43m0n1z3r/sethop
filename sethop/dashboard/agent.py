"""Explicit local-only collector agent and attach IPC client.

POSIX uses a Unix domain socket with 0600 permissions. Windows uses loopback
TCP with a random per-user token stored in a 0600 token file. The agent is
never auto-started from the TUI.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import signal
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from ..collector import Collector, SNAPSHOT_SCHEMA_VERSION
from ..paths import Paths


def agent_socket_path(paths: Paths) -> Path:
    return paths.state_dir / "agent.sock"


def agent_endpoint_file(paths: Paths) -> Path:
    return paths.state_dir / "agent.json"


def _ensure_private_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


class CollectorAgentServer:
    """Single explicit local process exposing collector snapshots over local IPC."""

    def __init__(
        self,
        collector: Collector,
        paths: Paths,
        refresh_interval: float = 2.0,
        socket_path: Optional[Path] = None,
        token: Optional[str] = None,
        action_handler: Optional[Callable[[str], Dict[str, Any]]] = None,
    ) -> None:
        self.collector = collector
        self.paths = paths
        self.refresh_interval = max(1.0, float(refresh_interval))
        self.socket_path = Path(socket_path) if socket_path is not None else agent_socket_path(paths)
        self.token = token or secrets.token_hex(24)
        self._action_handler = action_handler
        self._use_unix = hasattr(socket, "AF_UNIX") and paths.platform != "windows"
        self._stop = threading.Event()
        self._server_sock: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None
        self._refresh_thread: Optional[threading.Thread] = None
        self.bound_port: Optional[int] = None

    def _handle_request(self, raw: bytes) -> Dict[str, Any]:
        try:
            req = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {"ok": False, "error": "invalid json"}
        if not isinstance(req, dict):
            return {"ok": False, "error": "invalid request"}

        # Require matching per-user token on loopback TCP (and verify if provided on Unix).
        req_token = str(req.get("token", ""))
        if not hmac.compare_digest(req_token, self.token):
            return {"ok": False, "error": "unauthorized"}

        cmd = req.get("cmd")
        if cmd == "snapshot":
            snap = self.collector.last_snapshot or self.collector.refresh(force_egress=False)
            return {
                "ok": True,
                "schema_version": SNAPSHOT_SCHEMA_VERSION,
                "snapshot": snap.to_dict(),
            }
        if cmd == "refresh":
            snap = self.collector.refresh(force_egress=bool(req.get("force_egress", False)))
            return {
                "ok": True,
                "schema_version": SNAPSHOT_SCHEMA_VERSION,
                "snapshot": snap.to_dict(),
            }
        if cmd == "action" and self._action_handler is not None:
            name = str(req.get("name", ""))
            return self._action_handler(name)
        if cmd == "ping":
            return {"ok": True, "schema_version": SNAPSHOT_SCHEMA_VERSION}
        return {"ok": False, "error": f"unknown command: {cmd}"}

    def _serve_client(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(3.0)
            buf = b""
            while b"\n" not in buf and len(buf) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
            line = buf.split(b"\n", 1)[0]
            if not line:
                return
            resp = self._handle_request(line)
            conn.sendall((json.dumps(resp, sort_keys=True) + "\n").encode("utf-8"))
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def start(self, background: bool = False) -> None:
        self._stop.clear()
        self.collector.refresh(force_egress=True)
        self.paths.state_dir.mkdir(parents=True, exist_ok=True)

        if self._use_unix:
            if self.socket_path.exists():
                try:
                    self.socket_path.unlink()
                except OSError:
                    pass
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(self.socket_path))
            os.chmod(self.socket_path, 0o600)
            meta = {"transport": "unix", "socket": str(self.socket_path), "token": self.token, "schema_version": SNAPSHOT_SCHEMA_VERSION}
        else:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            self.bound_port = int(srv.getsockname()[1])
            meta = {"transport": "tcp", "host": "127.0.0.1", "port": self.bound_port, "token": self.token, "schema_version": SNAPSHOT_SCHEMA_VERSION}

        srv.listen(16)
        srv.settimeout(0.5)
        self._server_sock = srv
        _ensure_private_file(agent_endpoint_file(self.paths), (json.dumps(meta, indent=2) + "\n").encode("utf-8"))

        def _refresh_loop() -> None:
            while not self._stop.wait(self.refresh_interval):
                try:
                    self.collector.refresh(force_egress=False)
                except Exception:
                    pass

        def _accept_loop() -> None:
            while not self._stop.is_set():
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                threading.Thread(target=self._serve_client, args=(conn,), daemon=True).start()

        self._refresh_thread = threading.Thread(target=_refresh_loop, daemon=True)
        self._refresh_thread.start()
        if background:
            self._accept_thread = threading.Thread(target=_accept_loop, daemon=True)
            self._accept_thread.start()
            return
        try:
            _accept_loop()
        finally:
            self.stop()

    def stop(self) -> None:
        self._stop.set()
        srv = self._server_sock
        self._server_sock = None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        if self._use_unix and self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass
        ep = agent_endpoint_file(self.paths)
        if ep.exists():
            try:
                ep.unlink()
            except OSError:
                pass


class AgentClient:
    """Connects to an explicitly running local CollectorAgentServer."""

    def __init__(self, paths: Paths, timeout: float = 2.0) -> None:
        self.paths = paths
        self.timeout = timeout

    def _load_meta(self) -> Optional[Dict[str, Any]]:
        ep = agent_endpoint_file(self.paths)
        if not ep.is_file():
            return None
        try:
            data = json.loads(ep.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def request(self, cmd: str, **kwargs: Any) -> Tuple[bool, Dict[str, Any]]:
        meta = self._load_meta()
        if not meta:
            return False, {"error": "agent not running"}
        if meta.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
            return False, {"error": "incompatible agent schema version"}
        payload = {"cmd": cmd, "token": meta.get("token", ""), **kwargs}
        raw = (json.dumps(payload) + "\n").encode("utf-8")

        sock: Optional[socket.socket] = None
        try:
            if meta.get("transport") == "unix" and hasattr(socket, "AF_UNIX"):
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(self.timeout)
                sock.connect(str(meta["socket"]))
            else:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(self.timeout)
                sock.connect((str(meta.get("host", "127.0.0.1")), int(meta["port"])))
            sock.sendall(raw)
            buf = b""
            while b"\n" not in buf and len(buf) < 1024 * 1024:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
            resp = json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
            if not isinstance(resp, dict):
                return False, {"error": "invalid agent response"}
            return bool(resp.get("ok")), resp
        except (OSError, ValueError, KeyError) as exc:
            return False, {"error": str(exc)}
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def fetch_snapshot(self) -> Tuple[bool, Optional[Dict[str, Any]], str]:
        ok, resp = self.request("snapshot")
        if not ok:
            return False, None, str(resp.get("error", "agent unavailable"))
        if resp.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
            return False, None, "snapshot schema mismatch"
        snap = resp.get("snapshot")
        if not isinstance(snap, dict):
            return False, None, "missing snapshot payload"
        return True, snap, ""


def run_agent(collector: Collector, paths: Paths, refresh_interval: float = 2.0) -> int:
    server = CollectorAgentServer(collector, paths, refresh_interval=refresh_interval)

    def _handle_sig(signum: int, frame: object) -> None:
        threading.Thread(target=server.stop, daemon=True).start()

    prev_int = signal.getsignal(signal.SIGINT)
    prev_term = signal.getsignal(signal.SIGTERM) if hasattr(signal, "SIGTERM") else None
    try:
        signal.signal(signal.SIGINT, _handle_sig)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_sig)
    except ValueError:
        pass

    try:
        server.start(background=True)
        while not server._stop.wait(0.25):
            pass
    finally:
        server.stop()
        try:
            signal.signal(signal.SIGINT, prev_int)
            if prev_term is not None and hasattr(signal, "SIGTERM"):
                signal.signal(signal.SIGTERM, prev_term)
        except ValueError:
            pass
    return 0


__all__ = [
    "AgentClient",
    "CollectorAgentServer",
    "agent_endpoint_file",
    "agent_socket_path",
    "run_agent",
]
