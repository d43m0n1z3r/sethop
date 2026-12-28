"""Non-blocking notification fan-out for desktop tools and webhooks."""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .util import CommandResult, run_cmd

_URL_RE = re.compile(r"https?://[^\s\"']+")


def _redact_url_in_msg(text: str) -> str:
    return _URL_RE.sub("<redacted-url>", text)


@dataclass
class NotifyConfig:
    enabled: bool = False
    desktop: bool = False
    cooldown_seconds: float = 60.0
    events: Tuple[str, ...] = (
        "quota_hit",
        "hop_failed",
        "service_down",
        "heal_failed",
        "heal_recovered",
    )
    ntfy_url_env: str = ""
    discord_webhook_env: str = ""
    slack_webhook_env: str = ""
    timeout_seconds: float = 5.0
    max_retries: int = 2

    @classmethod
    def from_mapping(cls, data: Optional[Mapping[str, object]]) -> "NotifyConfig":
        if not data:
            return cls()
        ev = data.get("events")
        events_tuple = tuple(str(x) for x in ev) if isinstance(ev, (list, tuple)) else cls.events
        return cls(
            enabled=bool(data.get("enabled", False)),
            desktop=bool(data.get("desktop", False)),
            cooldown_seconds=float(data.get("cooldown_seconds", 60)),  # type: ignore[arg-type]
            events=events_tuple,
            ntfy_url_env=str(data.get("ntfy_url_env", "") or ""),
            discord_webhook_env=str(data.get("discord_webhook_env", "") or ""),
            slack_webhook_env=str(data.get("slack_webhook_env", "") or ""),
        )


@dataclass
class Notification:
    event: str
    title: str
    message: str
    ts: float


HttpPostFn = Callable[[str, bytes, Mapping[str, str], float], Tuple[int, str]]
RunnerFn = Callable[..., CommandResult]


def _default_http_post(url: str, body: bytes, headers: Mapping[str, str], timeout: float) -> Tuple[int, str]:
    req = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), ""
    except urllib.error.HTTPError as exc:
        return int(exc.code), f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 0, _redact_url_in_msg(str(exc))


def send_desktop(
    platform: str,
    title: str,
    message: str,
    *,
    env: Optional[Mapping[str, str]] = None,
    runner: RunnerFn = run_cmd,
) -> Tuple[bool, str]:
    """Send a desktop notification safely without shell interpolation."""
    env_map = os.environ if env is None else env
    if platform == "linux":
        if not (env_map.get("DISPLAY") or env_map.get("WAYLAND_DISPLAY") or env_map.get("DBUS_SESSION_BUS_ADDRESS")):
            return False, "no desktop session bus/display"
        if not shutil.which("notify-send", path=env_map.get("PATH")):
            return False, "notify-send not found"
        argv = ["notify-send", "--app-name=sethop", title, message]
    elif platform == "macos":
        if not shutil.which("osascript", path=env_map.get("PATH")):
            return False, "osascript not found"
        # Pass title/message via argv to avoid AppleScript string injection.
        script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
        argv = ["osascript", "-e", script, "--", title, message]
    elif platform == "windows":
        pwsh = shutil.which("powershell.exe", path=env_map.get("PATH")) or shutil.which("pwsh", path=env_map.get("PATH"))
        if not pwsh:
            return False, "powershell not found"
        ps_script = (
            "$t = $env:SETHOP_NOTIFY_TITLE; $m = $env:SETHOP_NOTIFY_MSG; "
            "[void][System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms'); "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Information; "
            "$n.Visible = $true; $n.ShowBalloonTip(4000, $t, $m, 'Info')"
        )
        argv = [pwsh, "-NoProfile", "-NonInteractive", "-Command", ps_script]
        env_with_msg = dict(env_map)
        env_with_msg["SETHOP_NOTIFY_TITLE"] = title
        env_with_msg["SETHOP_NOTIFY_MSG"] = message
        try:
            rc, _, err, run_err = runner(argv, timeout=6.0, env=env_with_msg)
        except TypeError:
            rc, _, err, run_err = runner(argv)
        if run_err or rc != 0:
            return False, run_err or (err.strip() or f"exit {rc}")
        return True, "windows toast sent"
    else:
        return False, f"unsupported platform: {platform}"

    try:
        rc, _, err, run_err = runner(argv, timeout=5.0)
    except TypeError:
        rc, _, err, run_err = runner(argv)
    if run_err or rc != 0:
        return False, run_err or (err.strip() or f"exit {rc}")
    return True, "desktop notification sent"


def _post_with_retries(
    url: str,
    body: bytes,
    headers: Mapping[str, str],
    timeout: float,
    max_retries: int,
    poster: HttpPostFn,
) -> Tuple[bool, str]:
    last_err = ""
    attempts = max(1, int(max_retries) + 1)
    for _ in range(attempts):
        status, err = poster(url, body, headers, timeout)
        if 200 <= status < 300:
            return True, f"http {status}"
        last_err = _redact_url_in_msg(err or f"http {status}")
        if 400 <= status < 500 and status != 429:
            break
    return False, last_err or "webhook failed"


def send_ntfy(
    url: str,
    title: str,
    message: str,
    timeout: float = 5.0,
    max_retries: int = 2,
    poster: HttpPostFn = _default_http_post,
) -> Tuple[bool, str]:
    headers = {"Title": title[:120], "Content-Type": "text/plain; charset=utf-8"}
    return _post_with_retries(url, message.encode("utf-8"), headers, timeout, max_retries, poster)


def send_discord(
    url: str,
    title: str,
    message: str,
    timeout: float = 5.0,
    max_retries: int = 2,
    poster: HttpPostFn = _default_http_post,
) -> Tuple[bool, str]:
    payload = {
        "content": f"**{title}**\n{message}"[:1900],
        "allowed_mentions": {"parse": []},
    }
    headers = {"Content-Type": "application/json"}
    return _post_with_retries(
        url,
        json.dumps(payload).encode("utf-8"),
        headers,
        timeout,
        max_retries,
        poster,
    )


def send_slack(
    url: str,
    title: str,
    message: str,
    timeout: float = 5.0,
    max_retries: int = 2,
    poster: HttpPostFn = _default_http_post,
) -> Tuple[bool, str]:
    payload = {"text": f"*{title}*\n{message}"[:3000]}
    headers = {"Content-Type": "application/json"}
    return _post_with_retries(
        url,
        json.dumps(payload).encode("utf-8"),
        headers,
        timeout,
        max_retries,
        poster,
    )


class Notifier:
    """Bounded async notification dispatcher with event filtering and deduplication."""

    def __init__(
        self,
        config: Optional[NotifyConfig] = None,
        *,
        platform: str = "linux",
        env: Optional[Mapping[str, str]] = None,
        runner: RunnerFn = run_cmd,
        poster: HttpPostFn = _default_http_post,
        clock: Callable[[], float] = time.monotonic,
        audit_fn: Optional[Callable[[str, str, str], None]] = None,
        max_queue: int = 64,
        start_worker: bool = True,
    ) -> None:
        self.config = config or NotifyConfig()
        self.platform = platform
        self.env = dict(os.environ if env is None else env)
        self.runner = runner
        self.poster = poster
        self._clock = clock
        self._audit = audit_fn
        self._queue: "queue.Queue[Optional[Notification]]" = queue.Queue(maxsize=max(1, max_queue))
        self._last_sent: Dict[str, float] = {}
        self._lock = threading.Lock()
        self._closed = False
        self._worker: Optional[threading.Thread] = None
        if start_worker:
            self._worker = threading.Thread(target=self._run_loop, name="sethop-notify", daemon=True)
            self._worker.start()

    def enqueue(self, event: str, title: str, message: str) -> bool:
        if not self.config.enabled:
            return False
        if event not in self.config.events:
            return False
        now = self._clock()
        with self._lock:
            last = self._last_sent.get(event)
            if last is not None and (now - last) < self.config.cooldown_seconds:
                return False
            self._last_sent[event] = now
        note = Notification(event=event, title=title, message=message, ts=now)
        try:
            self._queue.put_nowait(note)
            return True
        except queue.Full:
            return False

    def dispatch_one(self, note: Notification) -> List[Tuple[str, bool, str]]:
        results: List[Tuple[str, bool, str]] = []
        if self.config.desktop:
            ok, detail = send_desktop(self.platform, note.title, note.message, env=self.env, runner=self.runner)
            results.append(("desktop", ok, detail))

        if self.config.ntfy_url_env:
            url = self.env.get(self.config.ntfy_url_env, "").strip()
            if url:
                ok, detail = send_ntfy(
                    url,
                    note.title,
                    note.message,
                    timeout=self.config.timeout_seconds,
                    max_retries=self.config.max_retries,
                    poster=self.poster,
                )
                results.append(("ntfy", ok, _redact_url_in_msg(detail)))

        if self.config.discord_webhook_env:
            url = self.env.get(self.config.discord_webhook_env, "").strip()
            if url:
                ok, detail = send_discord(
                    url,
                    note.title,
                    note.message,
                    timeout=self.config.timeout_seconds,
                    max_retries=self.config.max_retries,
                    poster=self.poster,
                )
                results.append(("discord", ok, _redact_url_in_msg(detail)))

        if self.config.slack_webhook_env:
            url = self.env.get(self.config.slack_webhook_env, "").strip()
            if url:
                ok, detail = send_slack(
                    url,
                    note.title,
                    note.message,
                    timeout=self.config.timeout_seconds,
                    max_retries=self.config.max_retries,
                    poster=self.poster,
                )
                results.append(("slack", ok, _redact_url_in_msg(detail)))

        if self._audit is not None:
            for channel, ok, detail in results:
                self._audit(note.event, f"{channel}:{'ok' if ok else 'failed'}", _redact_url_in_msg(detail))
        return results

    def _run_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                break
            try:
                self.dispatch_one(item)
            except Exception:
                pass
            finally:
                self._queue.task_done()

    def flush(self, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while self._queue.unfinished_tasks > 0 and time.monotonic() < deadline:
            time.sleep(0.02)

    def close(self, timeout: float = 2.0) -> None:
        if self._closed:
            return
        self._closed = True
        if self._worker is not None:
            try:
                self._queue.put(None, timeout=0.5)
            except queue.Full:
                pass
            self._worker.join(timeout=timeout)


__all__ = [
    "Notification",
    "Notifier",
    "NotifyConfig",
    "send_desktop",
    "send_discord",
    "send_ntfy",
    "send_slack",
]
