"""Append-only, size-rotated JSONL event store, state persistence, and analytics."""

from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .config import redact_mapping
from .paths import Paths
from .util import atomic_write_text

try:
    import fcntl as _fcntl
except ImportError:  # Windows
    _fcntl = None  # type: ignore[assignment]

try:
    import msvcrt as _msvcrt
except ImportError:  # POSIX
    _msvcrt = None  # type: ignore[assignment]


def _acquire_file_lock(lock_fh: Any) -> bool:
    """Acquire an exclusive advisory lock using fcntl (POSIX) or msvcrt (Windows)."""
    if _fcntl is not None:
        _fcntl.flock(lock_fh.fileno(), _fcntl.LOCK_EX)
        return True
    if _msvcrt is not None:
        lock_fh.seek(0, os.SEEK_END)
        if lock_fh.tell() == 0:
            lock_fh.write(b"\0")
            lock_fh.flush()
        lock_fh.seek(0)
        _msvcrt.locking(lock_fh.fileno(), _msvcrt.LK_LOCK, 1)
        return True
    return False


def _release_file_lock(lock_fh: Any) -> None:
    """Release an exclusive advisory lock acquired with _acquire_file_lock."""
    if _fcntl is not None:
        _fcntl.flock(lock_fh.fileno(), _fcntl.LOCK_UN)
    elif _msvcrt is not None:
        lock_fh.seek(0)
        _msvcrt.locking(lock_fh.fileno(), _msvcrt.LK_UNLCK, 1)

STATE_SCHEMA = 1
SPARK_CHARS = "▁▂▃▄▅▆▇█"


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).replace(microsecond=0).isoformat()


def _parse_ts(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str) and value:
        try:
            iso = value.replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def percentile(values: Sequence[float], pct: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return ordered[lo]
    frac = rank - lo
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


def sparkline(values: Sequence[float]) -> str:
    if not values:
        return ""
    hi = max(values)
    lo = min(values)
    if hi == lo:
        return SPARK_CHARS[0] * len(values) if hi == 0 else SPARK_CHARS[len(SPARK_CHARS) // 2] * len(values)
    span = hi - lo
    out = []
    for v in values:
        idx = int(round(((v - lo) / span) * (len(SPARK_CHARS) - 1)))
        idx = max(0, min(len(SPARK_CHARS) - 1, idx))
        out.append(SPARK_CHARS[idx])
    return "".join(out)


def next_quota_reset(reset_time_utc: str = "01:05", now: Optional[float] = None) -> Dict[str, Any]:
    """Return next UTC quota reset timestamp and countdown."""
    ts = time.time() if now is None else now
    dt_now = datetime.fromtimestamp(ts, tz=timezone.utc)
    try:
        hour_s, min_s = reset_time_utc.split(":", 1)
        hour, minute = int(hour_s), int(min_s)
    except ValueError:
        hour, minute = 1, 5
    target = dt_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= dt_now:
        target = target + timedelta(days=1)
    rem = max(0, int((target - dt_now).total_seconds()))
    h, r = divmod(rem, 3600)
    m, s = divmod(r, 60)
    return {
        "next_reset_utc": target.replace(microsecond=0).isoformat(),
        "seconds_remaining": rem,
        "formatted": f"{h:02d}h {m:02d}m {s:02d}s",
    }


def default_state() -> Dict[str, Any]:
    return {
        "schema": STATE_SCHEMA,
        "rotation_count": 0,
        "last_hop_ts": None,
        "hops_total": 0,
        "quota_hits_total": 0,
        "last_burnt_count": 0,
        "migrated_legacy_dashboard": False,
        "heal_actions_total": {},
        "log_cursor": {},
    }


def load_state(paths: Paths) -> Tuple[Dict[str, Any], bool]:
    """Load collector/history state, migrating legacy dashboard counters once.

    Returns (state_dict, migrated_flag).
    """
    state = default_state()
    state_file = paths.collector_state_file
    if state_file.is_file():
        try:
            raw = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                state.update(raw)
        except (OSError, ValueError, TypeError):
            pass

    migrated = False
    if not state.get("migrated_legacy_dashboard"):
        legacy = paths.dashboard_state_file
        if legacy.is_file():
            try:
                old = json.loads(legacy.read_text(encoding="utf-8"))
                if isinstance(old, dict):
                    old_rot = max(0, int(old.get("rotation_count", 0) or 0))
                    if old_rot > int(state.get("rotation_count", 0) or 0):
                        state["rotation_count"] = old_rot
                    old_hop = old.get("last_hop_ts")
                    if isinstance(old_hop, str) and old_hop and not state.get("last_hop_ts"):
                        state["last_hop_ts"] = old_hop
                    migrated = True
            except (OSError, ValueError, TypeError):
                pass
        if migrated:
            state["migrated_legacy_dashboard"] = True
    return state, migrated


def save_state(paths: Paths, state: Mapping[str, Any]) -> None:
    payload = dict(state)
    payload["schema"] = STATE_SCHEMA
    atomic_write_text(
        paths.collector_state_file,
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        mode=0o600 if os.name != "nt" else None,
    )


class HistoryStore:
    """Append-only, size-rotated JSONL event store."""

    def __init__(
        self,
        path: Path,
        enabled: bool = True,
        max_bytes: int = 10 * 1024 * 1024,
        max_files: int = 5,
        retention_days: int = 30,
        writable: bool = True,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self.enabled = bool(enabled)
        self.max_bytes = max(1024, int(max_bytes))
        self.max_files = max(1, int(max_files))
        self.retention_days = max(1, int(retention_days))
        self.writable = bool(writable)
        self._clock = clock

    def _rotated_paths(self) -> List[Path]:
        """Return existing history files ordered oldest -> newest."""
        out: List[Path] = []
        for idx in range(self.max_files, 0, -1):
            cand = self.path.with_name(f"{self.path.name}.{idx}")
            if cand.is_file():
                out.append(cand)
        if self.path.is_file():
            out.append(self.path)
        return out

    def _rotate_if_needed(self, incoming_bytes: int) -> None:
        try:
            if not self.path.is_file():
                return
            if self.path.stat().st_size + incoming_bytes <= self.max_bytes:
                return
        except OSError:
            return

        oldest = self.path.with_name(f"{self.path.name}.{self.max_files}")
        if oldest.exists():
            try:
                oldest.unlink()
            except OSError:
                pass
        for idx in range(self.max_files - 1, 0, -1):
            src = self.path.with_name(f"{self.path.name}.{idx}")
            dst = self.path.with_name(f"{self.path.name}.{idx + 1}")
            if src.exists():
                try:
                    os.replace(src, dst)
                except OSError:
                    pass
        try:
            os.replace(self.path, self.path.with_name(f"{self.path.name}.1"))
        except OSError:
            pass

    def append(self, event_type: str, data: Mapping[str, Any], ts: Optional[float] = None) -> bool:
        if not self.enabled or not self.writable:
            return False
        now_ts = self._clock() if ts is None else ts
        record: Dict[str, Any] = {
            "ts": _iso_utc(now_ts),
            "ts_epoch": round(now_ts, 3),
            "type": event_type,
            "data": redact_mapping(dict(data)),
        }
        line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
        raw = line.encode("utf-8")
        lock_fh = None
        locked = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if _fcntl is not None or _msvcrt is not None:
                lock_path = self.path.with_name(f".{self.path.name}.lock")
                lock_fh = lock_path.open("a+b")
                locked = _acquire_file_lock(lock_fh)
            self._rotate_if_needed(len(raw))
            with self.path.open("ab") as fh:
                fh.write(raw)
            return True
        except OSError:
            return False
        finally:
            if lock_fh is not None:
                if locked:
                    try:
                        _release_file_lock(lock_fh)
                    except OSError:
                        pass
                try:
                    lock_fh.close()
                except OSError:
                    pass

    def read_events(
        self,
        since: Optional[float] = None,
        event_type: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        cutoff = since
        if cutoff is None and self.retention_days > 0:
            cutoff = self._clock() - (self.retention_days * 86400)
        events: List[Dict[str, Any]] = []
        for file_path in self._rotated_paths():
            try:
                with file_path.open("r", encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(rec, dict):
                            continue
                        if event_type and rec.get("type") != event_type:
                            continue
                        ts_val = _parse_ts(rec.get("ts_epoch") if rec.get("ts_epoch") is not None else rec.get("ts"))
                        if cutoff is not None and ts_val is not None and ts_val < cutoff:
                            continue
                        events.append(rec)
            except OSError:
                continue
        if limit is not None and limit >= 0:
            return events[-limit:] if limit > 0 else []
        return events


def compute_stats(
    events: Sequence[Mapping[str, Any]],
    reset_time_utc: str = "01:05",
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute hop, quota-hit, burnt-block, and heal analytics from events."""
    ts_now = time.time() if now is None else now
    day_ago = ts_now - 86400.0
    two_days_ago = ts_now - 172800.0

    hop_durations: List[float] = []
    hop_success = 0
    hop_failed = 0
    last_hop_duration: Optional[float] = None

    quota_total = 0
    quota_24h = 0
    quota_prev_24h = 0
    per_hour = [0] * 24
    per_day: Dict[str, int] = {}

    burnt_series: List[Tuple[float, int]] = []
    heal_total = 0
    heal_ok = 0
    heal_fail = 0

    for ev in events:
        etype = ev.get("type")
        data = ev.get("data") if isinstance(ev.get("data"), Mapping) else {}
        ev_ts = _parse_ts(ev.get("ts_epoch") if ev.get("ts_epoch") is not None else ev.get("ts"))

        if etype == "hop":
            dur = data.get("duration_s")
            if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur >= 0:
                hop_durations.append(float(dur))
                last_hop_duration = float(dur)
            ok = data.get("ok")
            if ok is True:
                hop_success += 1
            elif ok is False:
                hop_failed += 1
        elif etype == "quota_hit":
            quota_total += 1
            if ev_ts is not None:
                dt = datetime.fromtimestamp(ev_ts, tz=timezone.utc)
                day_key = dt.strftime("%Y-%m-%d")
                per_day[day_key] = per_day.get(day_key, 0) + 1
                if ev_ts >= day_ago:
                    quota_24h += 1
                    bucket = 23 - min(23, max(0, int((ts_now - ev_ts) // 3600)))
                    per_hour[bucket] += 1
                elif ev_ts >= two_days_ago:
                    quota_prev_24h += 1
        elif etype in ("guard_update", "snapshot"):
            burnt = data.get("burnt_count")
            if isinstance(burnt, int) and not isinstance(burnt, bool) and ev_ts is not None:
                burnt_series.append((ev_ts, burnt))
        elif etype == "heal_attempt":
            heal_total += 1
            result = str(data.get("result", "")).lower()
            if result in ("ok", "success", "recovered"):
                heal_ok += 1
            elif result in ("fail", "failed", "error"):
                heal_fail += 1

    hop_count = hop_success + hop_failed
    success_rate = round((hop_success / hop_count) * 100.0, 1) if hop_count > 0 else None

    if quota_24h > quota_prev_24h:
        trend = "rising"
    elif quota_24h < quota_prev_24h:
        trend = "falling"
    else:
        trend = "steady"

    burnt_series.sort(key=lambda pair: pair[0])
    burnt_current = burnt_series[-1][1] if burnt_series else 0
    burnt_peak = max((b for _, b in burnt_series), default=0)
    recent_burnt = [b for t, b in burnt_series if t >= day_ago]
    burnt_delta_24h = (recent_burnt[-1] - recent_burnt[0]) if len(recent_burnt) >= 2 else 0

    med = percentile(hop_durations, 50)
    p95 = percentile(hop_durations, 95)

    return {
        "events_count": len(events),
        "hops": {
            "total": hop_count,
            "succeeded": hop_success,
            "failed": hop_failed,
            "success_rate_pct": success_rate,
            "duration_median_s": round(med, 3) if med is not None else None,
            "duration_p95_s": round(p95, 3) if p95 is not None else None,
            "last_duration_s": round(last_hop_duration, 3) if last_hop_duration is not None else None,
        },
        "quota_hits": {
            "total": quota_total,
            "last_24h": quota_24h,
            "prev_24h": quota_prev_24h,
            "trend": trend,
            "per_hour_24h": per_hour,
            "sparkline_24h": sparkline(per_hour),
            "per_day": dict(sorted(per_day.items())),
        },
        "burnt_blocks": {
            "current": burnt_current,
            "peak": burnt_peak,
            "delta_24h": burnt_delta_24h,
            "samples": len(burnt_series),
        },
        "heal_attempts": {
            "total": heal_total,
            "succeeded": heal_ok,
            "failed": heal_fail,
        },
        "reset_countdown": next_quota_reset(reset_time_utc, now=ts_now),
    }


__all__ = [
    "HistoryStore",
    "STATE_SCHEMA",
    "compute_stats",
    "default_state",
    "load_state",
    "next_quota_reset",
    "percentile",
    "save_state",
    "sparkline",
]
