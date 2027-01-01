"""Incremental quota-log scanner with rotation, truncation, and dedup support."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .config import DEFAULT_QUOTA_PATTERNS

TIMESTAMP_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}|\d{2}:\d{2}:\d{2})\b"
)
_URL_SECRET_RE = re.compile(r"https?://[^\s\"']+")
_TOKEN_RE = re.compile(
    r"(?i)\b(bearer|token|api_?key|secret|password|authorization)\s*[:=]\s*([^\s,;\"']+)"
)
_MAX_SEEN_KEYS = 512
_MAX_TAIL_LINES = 200


def redact_log_summary(text: str) -> str:
    """Remove likely secrets, tokens, and query strings from a log summary."""
    def _scrub_url(match: re.Match) -> str:
        url = match.group(0)
        if "?" in url:
            url = url.split("?", 1)[0] + "?<redacted>"
        if any(tok in url.lower() for tok in ("webhook", "hooks/", "token")):
            parts = url.split("/")
            if len(parts) > 4:
                return "/".join(parts[:4] + ["<redacted>"])
        return url

    out = _URL_SECRET_RE.sub(_scrub_url, text)
    out = _TOKEN_RE.sub(lambda m: f"{m.group(1)}=<redacted>", out)
    return out


def parse_log_entry(line: str) -> Tuple[Optional[str], str]:
    """Extract (display_timestamp, human_message) from logfmt or plain lines."""
    ts_display: Optional[str] = None
    ts_m = re.search(r'\btimestamp=([^\s"]+)', line)
    if ts_m:
        raw_ts = ts_m.group(1)
        try:
            iso = raw_ts.replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is not None:
                dt = dt.astimezone()
            ts_display = dt.strftime("%H:%M:%S")
        except ValueError:
            ts_display = raw_ts[:19]
    else:
        m = TIMESTAMP_RE.search(line)
        if m:
            ts_display = m.group(1)

    cause_m = re.search(r'\bcause="([^"]+)"', line)
    msg_m = re.search(r'\bmessage="([^"]+)"', line)
    if cause_m:
        return ts_display, cause_m.group(1)
    if msg_m:
        return ts_display, msg_m.group(1)
    return ts_display, line.strip()


def _file_id(st) -> str:
    dev = getattr(st, "st_dev", 0)
    ino = getattr(st, "st_ino", 0)
    return f"{dev}:{ino}"


def _line_hash(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8", errors="replace")).hexdigest()[:16]


def find_latest_log(log_dir: Optional[Path]) -> Optional[Path]:
    """Pick the most recently modified candidate log file."""
    if log_dir is None or not log_dir.exists():
        return None
    if log_dir.is_file():
        return log_dir
    direct = log_dir / "opencode.log"
    candidates: List[Path] = []
    if direct.exists() and direct.is_file():
        candidates.append(direct)
    try:
        for p in log_dir.glob("*.log"):
            if p.is_file() and p != direct:
                candidates.append(p)
    except OSError:
        pass
    if not candidates:
        return None

    def _mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return -1.0

    return max(candidates, key=_mtime)


def find_latest_log_in_dirs(log_dirs: Sequence[Path]) -> Optional[Path]:
    """Pick the most recently modified candidate log file across directories."""
    seen: set[str] = set()
    candidates: List[Path] = []
    for d in log_dirs:
        if d is None:
            continue
        found = find_latest_log(d)
        if found is None:
            continue
        key = str(found)
        if key not in seen:
            seen.add(key)
            candidates.append(found)
    if not candidates:
        return None

    def _mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return -1.0

    return max(candidates, key=_mtime)


@dataclass
class QuotaHitEvent:
    source: str
    offset: int
    line_hash: str
    timestamp: Optional[str]
    summary: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "offset": self.offset,
            "line_hash": self.line_hash,
            "timestamp": self.timestamp,
            "summary": self.summary,
        }


@dataclass
class LogCursor:
    path: Optional[str] = None
    file_id: Optional[str] = None
    size: int = 0
    offset: int = 0
    partial_line: str = ""
    cumulative_hits: int = 0
    last_quota_hit: Optional[str] = None
    last_quota_ts: Optional[str] = None
    last_seen_line: Optional[str] = None
    seen_keys: List[str] = field(default_factory=list)
    seeded: bool = False

    def remember(self, key: str) -> None:
        if key not in self.seen_keys:
            self.seen_keys.append(key)
            if len(self.seen_keys) > _MAX_SEEN_KEYS:
                self.seen_keys = self.seen_keys[-_MAX_SEEN_KEYS:]

    def has_seen(self, key: str) -> bool:
        return key in self.seen_keys

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "file_id": self.file_id,
            "size": self.size,
            "offset": self.offset,
            "partial_line": self.partial_line,
            "cumulative_hits": self.cumulative_hits,
            "last_quota_hit": self.last_quota_hit,
            "last_quota_ts": self.last_quota_ts,
            "last_seen_line": self.last_seen_line,
            "seen_keys": list(self.seen_keys[-_MAX_SEEN_KEYS:]),
            "seeded": self.seeded,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "LogCursor":
        if not isinstance(data, dict):
            return cls()
        seen = data.get("seen_keys")
        seen_list = [str(x) for x in seen if isinstance(x, str)][-_MAX_SEEN_KEYS:] if isinstance(seen, list) else []
        return cls(
            path=str(data["path"]) if data.get("path") else None,
            file_id=str(data["file_id"]) if data.get("file_id") else None,
            size=max(0, int(data.get("size", 0) or 0)),
            offset=max(0, int(data.get("offset", 0) or 0)),
            partial_line=str(data.get("partial_line", "") or ""),
            cumulative_hits=max(0, int(data.get("cumulative_hits", 0) or 0)),
            last_quota_hit=str(data["last_quota_hit"]) if data.get("last_quota_hit") else None,
            last_quota_ts=str(data["last_quota_ts"]) if data.get("last_quota_ts") else None,
            last_seen_line=str(data["last_seen_line"]) if data.get("last_seen_line") else None,
            seen_keys=seen_list,
            seeded=bool(data.get("seeded", False)),
        )


@dataclass
class LogScanResult:
    log_file: Optional[Path]
    events: List[QuotaHitEvent]
    tail_lines: List[str]
    total_hits: int
    last_quota_hit: Optional[str]
    last_quota_ts: Optional[str]
    seeded: bool = False
    rotated: bool = False
    truncated: bool = False


class LogScanner:
    """Stateful incremental reader for OpenCode / openhop log files."""

    def __init__(
        self,
        cursor: Optional[LogCursor] = None,
        patterns: Optional[Sequence[str]] = None,
        seed_bytes: int = 524288,
        log_finder: Optional[Callable[[Optional[Path]], Optional[Path]]] = None,
    ) -> None:
        self.cursor = cursor or LogCursor()
        raw_pats = list(patterns) if patterns is not None else list(DEFAULT_QUOTA_PATTERNS)
        self.patterns = [re.compile(p, re.IGNORECASE) for p in raw_pats]
        self.seed_bytes = max(0, int(seed_bytes))
        self._log_finder = log_finder or find_latest_log
        self.tail_lines: List[str] = []

    def _matches(self, line: str) -> bool:
        return any(pat.search(line) for pat in self.patterns)

    def _load_tail_lines(self, log_file: Path, size: int) -> None:
        if self.tail_lines or size <= 0:
            return
        read_len = min(size, max(self.seed_bytes, 65536))
        try:
            with log_file.open("rb") as fh:
                if size > read_len:
                    fh.seek(size - read_len)
                raw = fh.read(read_len)
            lines = raw.decode("utf-8", errors="replace").splitlines()
            if size > read_len and lines:
                lines = lines[1:]
            self.tail_lines = lines[-_MAX_TAIL_LINES:]
        except OSError:
            pass

    def scan(self, log_dir: Optional[Any]) -> LogScanResult:
        if isinstance(log_dir, (list, tuple)):
            if self._log_finder is find_latest_log:
                log_file = find_latest_log_in_dirs(log_dir)
            else:
                found: Optional[Path] = None
                for d in log_dir:
                    cand = self._log_finder(d)
                    if cand is not None:
                        found = cand
                        break
                log_file = found
        else:
            log_file = self._log_finder(log_dir)
        if log_file is None:
            return LogScanResult(
                log_file=None,
                events=[],
                tail_lines=[],
                total_hits=self.cursor.cumulative_hits,
                last_quota_hit=self.cursor.last_quota_hit,
                last_quota_ts=self.cursor.last_quota_ts,
            )

        try:
            st = log_file.stat()
        except OSError:
            return LogScanResult(
                log_file=log_file,
                events=[],
                tail_lines=list(self.tail_lines),
                total_hits=self.cursor.cumulative_hits,
                last_quota_hit=self.cursor.last_quota_hit,
                last_quota_ts=self.cursor.last_quota_ts,
            )

        fid = _file_id(st)
        size = st.st_size
        path_str = str(log_file)
        seeded = False
        rotated = False
        truncated = False
        drop_first_partial = False

        if not self.cursor.seeded and self.cursor.path is None:
            # First run: seed from tail once, then read only new bytes.
            seeded = True
            self.cursor.seeded = True
            self.cursor.path = path_str
            self.cursor.file_id = fid
            if self.seed_bytes > 0 and size > self.seed_bytes:
                self.cursor.offset = size - self.seed_bytes
                drop_first_partial = True
            else:
                self.cursor.offset = 0
            self.cursor.partial_line = ""
            self.tail_lines = []
        elif self.cursor.path != path_str or (self.cursor.file_id and self.cursor.file_id != fid):
            # Log rotated or switched to a newer log candidate; keep cumulative counts.
            rotated = True
            self.cursor.path = path_str
            self.cursor.file_id = fid
            if self.seed_bytes > 0 and size > self.seed_bytes:
                self.cursor.offset = size - self.seed_bytes
                drop_first_partial = True
            else:
                self.cursor.offset = 0
            self.cursor.partial_line = ""
            self.tail_lines = []
        elif size < self.cursor.offset:
            # File truncated in place; keep cumulative counts and seen keys.
            truncated = True
            self.cursor.offset = 0
            self.cursor.partial_line = ""
            self.tail_lines = []
        elif size == self.cursor.offset:
            # Nothing new since last scan; populate tail cache once after restart.
            self.cursor.size = size
            self._load_tail_lines(log_file, size)
            return LogScanResult(
                log_file=log_file,
                events=[],
                tail_lines=list(self.tail_lines),
                total_hits=self.cursor.cumulative_hits,
                last_quota_hit=self.cursor.last_quota_hit,
                last_quota_ts=self.cursor.last_quota_ts,
            )

        start_offset = self.cursor.offset
        try:
            with log_file.open("rb") as fh:
                fh.seek(start_offset)
                raw = fh.read(size - start_offset)
        except OSError:
            return LogScanResult(
                log_file=log_file,
                events=[],
                tail_lines=list(self.tail_lines),
                total_hits=self.cursor.cumulative_hits,
                last_quota_hit=self.cursor.last_quota_hit,
                last_quota_ts=self.cursor.last_quota_ts,
            )

        new_offset = start_offset + len(raw)
        # Process line-by-line keeping byte offsets exact for dedup.
        events: List[QuotaHitEvent] = []
        completed_lines: List[str] = []

        # Combine previous partial buffer with new raw bytes (encoded UTF-8).
        prefix_bytes = self.cursor.partial_line.encode("utf-8", errors="replace")
        buf = prefix_bytes + raw
        base_offset = start_offset - len(prefix_bytes)

        pos = 0
        while True:
            nl = buf.find(b"\n", pos)
            if nl == -1:
                break
            line_bytes = buf[pos:nl]
            if line_bytes.endswith(b"\r"):
                line_bytes = line_bytes[:-1]
            line_offset = max(0, base_offset + pos)
            pos = nl + 1
            if drop_first_partial:
                drop_first_partial = False
                continue
            line_text = line_bytes.decode("utf-8", errors="replace")
            completed_lines.append(line_text)
            cleaned = line_text.strip()
            if not cleaned or not self._matches(cleaned):
                continue
            lh = _line_hash(cleaned)
            dedup_key = f"{fid}:{line_offset}:{lh}"
            if self.cursor.has_seen(dedup_key):
                continue
            self.cursor.remember(dedup_key)
            ts_disp, raw_msg = parse_log_entry(cleaned)
            summary = redact_log_summary(raw_msg)[:240]
            self.cursor.cumulative_hits += 1
            self.cursor.last_quota_hit = summary
            self.cursor.last_quota_ts = ts_disp
            self.cursor.last_seen_line = cleaned
            events.append(
                QuotaHitEvent(
                    source=path_str,
                    offset=line_offset,
                    line_hash=lh,
                    timestamp=ts_disp,
                    summary=summary,
                )
            )

        trailing = buf[pos:]
        if drop_first_partial:
            # Entire chunk was a single partial line after a mid-line seek; ignore it.
            self.cursor.partial_line = ""
        else:
            self.cursor.partial_line = trailing.decode("utf-8", errors="replace")

        self.cursor.offset = new_offset
        self.cursor.size = size
        self.cursor.file_id = fid
        self.cursor.path = path_str

        if completed_lines:
            self.tail_lines = (self.tail_lines + completed_lines)[-_MAX_TAIL_LINES:]
        elif not self.tail_lines:
            self._load_tail_lines(log_file, size)

        return LogScanResult(
            log_file=log_file,
            events=events,
            tail_lines=list(self.tail_lines),
            total_hits=self.cursor.cumulative_hits,
            last_quota_hit=self.cursor.last_quota_hit,
            last_quota_ts=self.cursor.last_quota_ts,
            seeded=seeded,
            rotated=rotated,
            truncated=truncated,
        )


__all__ = [
    "LogCursor",
    "LogScanResult",
    "LogScanner",
    "QuotaHitEvent",
    "find_latest_log",
    "parse_log_entry",
    "redact_log_summary",
]
