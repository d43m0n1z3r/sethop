"""Unified usage tracking combining sethop routing metrics and OpenCode AI usage.

Reads OpenCode's local SQLite database strictly in read-only mode (mode=ro)
so live OpenCode sessions are never blocked or modified. Combines token/cost/
model/session counts with sethop's history.jsonl and guard state to surface
efficiency metrics like tokens-per-hop and unique egress /64s.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .config import ConfigResult
from .history import HistoryStore, load_state, percentile
from .paths import Paths
from .router import load_guard_state, prefix_key


def _empty_bucket() -> Dict[str, Any]:
    return {
        "sessions": 0,
        "messages": 0,
        "tokens_input": 0,
        "tokens_output": 0,
        "tokens_reasoning": 0,
        "tokens_cache_read": 0,
        "tokens_cache_write": 0,
        "tokens_total": 0,
        "cost_usd": 0.0,
    }


def _add_int(val: Any) -> int:
    try:
        return max(0, int(val or 0))
    except (ValueError, TypeError):
        return 0


def _add_float(val: Any) -> float:
    try:
        v = float(val or 0.0)
        return v if v >= 0 else 0.0
    except (ValueError, TypeError):
        return 0.0


def _parse_event_ts(ev: Mapping[str, Any]) -> Optional[float]:
    raw = ev.get("ts_epoch")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    ts_s = ev.get("ts")
    if isinstance(ts_s, str) and ts_s:
        try:
            iso = ts_s.replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _table_columns(con: sqlite3.Connection, table: str) -> set:
    try:
        rows = con.execute(f"PRAGMA table_info({table})").fetchall()
        return {str(r[1]) for r in rows}
    except sqlite3.Error:
        return set()


def read_opencode_usage(
    db_path: Optional[Path],
    days: int = 30,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Read-only aggregation of OpenCode session & assistant message usage."""
    ts_now = time.time() if now is None else now
    days = max(1, min(365, int(days)))
    dt_now = datetime.fromtimestamp(ts_now, tz=timezone.utc)
    today_start_s = dt_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    window_start_s = ts_now - (days * 86400.0)
    today_start_ms = today_start_s * 1000.0
    window_start_ms = window_start_s * 1000.0
    chart_days = min(days, 14)

    per_day: Dict[str, Dict[str, Any]] = {}
    for offset in range(chart_days - 1, -1, -1):
        dkey = (dt_now - timedelta(days=offset)).strftime("%Y-%m-%d")
        per_day[dkey] = {"tokens": 0, "messages": 0, "cost_usd": 0.0}

    result: Dict[str, Any] = {
        "available": False,
        "db_path": str(db_path) if db_path else "",
        "all_time": _empty_bucket(),
        "window": _empty_bucket(),
        "today": _empty_bucket(),
        "models": [],
        "per_day": per_day,
    }

    if db_path is None or not db_path.is_file():
        return result

    con: Optional[sqlite3.Connection] = None
    try:
        con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=2.0)
        tables = {
            str(r[0])
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "session_v2" in tables:
            cols = _table_columns(con, "session_v2")
            want = (
                "time_created",
                "time_updated",
                "tokens_input",
                "tokens_output",
                "tokens_reasoning",
                "tokens_cache_read",
                "tokens_cache_write",
                "cost",
                "model",
            )
            select_exprs = [c if c in cols else f"NULL AS {c}" for c in want]
            models_agg: Dict[str, Dict[str, Any]] = {}

            rows = con.execute(f"SELECT {', '.join(select_exprs)} FROM session_v2").fetchall()
            result["available"] = True
            for row in rows:
                t_created, t_updated, t_in, t_out, t_rea, t_cr, t_cw, cost, model_raw = row
                ti = _add_int(t_in)
                to = _add_int(t_out)
                tr = _add_int(t_rea)
                tcr = _add_int(t_cr)
                tcw = _add_int(t_cw)
                ttot = ti + to + tr + tcr + tcw
                cval = _add_float(cost)
                ref_ts = _add_float(t_updated) or _add_float(t_created)

                def _acc(bucket: Dict[str, Any]) -> None:
                    bucket["sessions"] += 1
                    bucket["tokens_input"] += ti
                    bucket["tokens_output"] += to
                    bucket["tokens_reasoning"] += tr
                    bucket["tokens_cache_read"] += tcr
                    bucket["tokens_cache_write"] += tcw
                    bucket["tokens_total"] += ttot
                    bucket["cost_usd"] += cval

                _acc(result["all_time"])
                if ref_ts >= window_start_ms:
                    _acc(result["window"])
                    model_name = _normalize_model_name(model_raw)
                    m_entry = models_agg.get(model_name)
                    if m_entry is None:
                        m_entry = {"model": model_name, "sessions": 0, "tokens_total": 0, "cost_usd": 0.0}
                        models_agg[model_name] = m_entry
                    m_entry["sessions"] += 1
                    m_entry["tokens_total"] += ttot
                    m_entry["cost_usd"] += cval
                if ref_ts >= today_start_ms:
                    _acc(result["today"])

            sorted_models = sorted(models_agg.values(), key=lambda m: m["tokens_total"], reverse=True)[:8]
            for m in sorted_models:
                m["cost_usd"] = round(m["cost_usd"], 4)
            result["models"] = sorted_models

        if "session_message" in tables:
            msg_cols = _table_columns(con, "session_message")
            if {"type", "time_created"}.issubset(msg_cols):
                has_data = "data" in msg_cols
                sql = (
                    "SELECT time_created, data FROM session_message "
                    "WHERE type = 'assistant' AND time_created >= ?"
                    if has_data
                    else "SELECT time_created, NULL FROM session_message "
                    "WHERE type = 'assistant' AND time_created >= ?"
                )
                msg_window = 0
                msg_today = 0
                for tc_ms, raw_data in con.execute(sql, (window_start_ms,)).fetchall():
                    t_ms = _add_float(tc_ms)
                    msg_window += 1
                    if t_ms >= today_start_ms:
                        msg_today += 1
                    dkey = datetime.fromtimestamp(t_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
                    if dkey in per_day:
                        per_day[dkey]["messages"] += 1
                        if raw_data:
                            tok, cst = _extract_message_tokens(raw_data)
                            per_day[dkey]["tokens"] += tok
                            per_day[dkey]["cost_usd"] += cst

                result["window"]["messages"] = msg_window
                result["today"]["messages"] = msg_today
                total_row = con.execute(
                    "SELECT COUNT(*) FROM session_message WHERE type = 'assistant'"
                ).fetchone()
                result["all_time"]["messages"] = int(total_row[0]) if total_row else msg_window
                result["available"] = True

        for key in ("all_time", "window", "today"):
            result[key]["cost_usd"] = round(result[key]["cost_usd"], 4)
        for day_info in per_day.values():
            day_info["cost_usd"] = round(day_info["cost_usd"], 4)
    except (sqlite3.Error, OSError):
        return result
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass
    return result


def _normalize_model_name(raw: Any) -> str:
    if not raw:
        return "unknown"
    text = str(raw).strip()
    if not text:
        return "unknown"
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                provider = str(obj.get("providerID") or obj.get("provider") or "").strip()
                model_id = str(obj.get("modelID") or obj.get("id") or obj.get("model") or "").strip()
                if provider and model_id:
                    return f"{provider}/{model_id}"
                if model_id:
                    return model_id
        except ValueError:
            pass
    return text[:64]


def _extract_message_tokens(raw_data: Any) -> Tuple[int, float]:
    if not raw_data:
        return 0, 0.0
    try:
        obj = json.loads(str(raw_data)) if not isinstance(raw_data, dict) else raw_data
    except ValueError:
        return 0, 0.0
    if not isinstance(obj, dict):
        return 0, 0.0
    tokens = obj.get("tokens")
    tot = 0
    if isinstance(tokens, dict):
        tot += _add_int(tokens.get("input"))
        tot += _add_int(tokens.get("output"))
        tot += _add_int(tokens.get("reasoning"))
        cache = tokens.get("cache")
        if isinstance(cache, dict):
            tot += _add_int(cache.get("read"))
            tot += _add_int(cache.get("write"))
    cost = _add_float(obj.get("cost"))
    return tot, cost


def read_routing_usage(
    events: Sequence[Mapping[str, Any]],
    state: Optional[Mapping[str, Any]] = None,
    guard_state: Optional[Mapping[str, Any]] = None,
    days: int = 30,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Aggregate hop, quota-hit, unique egress IP/colo, and uptime usage."""
    ts_now = time.time() if now is None else now
    days = max(1, min(365, int(days)))
    dt_now = datetime.fromtimestamp(ts_now, tz=timezone.utc)
    today_start_s = dt_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    window_start_s = ts_now - (days * 86400.0)

    hop_ok_window = 0
    hop_fail_window = 0
    hop_ok_today = 0
    hop_fail_today = 0
    hop_durations: List[float] = []
    hop_ok_timestamps: List[float] = []

    quota_window = 0
    quota_today = 0
    unique_ips = set()
    unique_prefixes = set()
    colos: Dict[str, int] = {}
    burnt_samples: List[int] = []

    warp_transitions: List[Tuple[float, str]] = []

    for ev in events:
        etype = ev.get("type")
        data = ev.get("data") if isinstance(ev.get("data"), Mapping) else {}
        ev_ts = _parse_event_ts(ev)
        if ev_ts is None or ev_ts < window_start_s:
            continue

        if etype == "hop":
            ok = data.get("ok")
            if ok is True:
                hop_ok_window += 1
                hop_ok_timestamps.append(ev_ts)
                if ev_ts >= today_start_s:
                    hop_ok_today += 1
            elif ok is False:
                hop_fail_window += 1
                if ev_ts >= today_start_s:
                    hop_fail_today += 1
            dur = data.get("duration_s")
            if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur >= 0:
                hop_durations.append(float(dur))
            post_ip = str(data.get("post_ip") or "").strip()
            if post_ip:
                unique_ips.add(post_ip)
                pkey = prefix_key(post_ip)
                if pkey:
                    unique_prefixes.add(pkey)
            colo = str(data.get("colo") or "").strip().upper()
            if colo:
                colos[colo] = colos.get(colo, 0) + 1
        elif etype == "quota_hit":
            quota_window += 1
            if ev_ts >= today_start_s:
                quota_today += 1
        elif etype in ("guard_update", "snapshot"):
            burnt = data.get("burnt_count")
            if isinstance(burnt, int) and not isinstance(burnt, bool):
                burnt_samples.append(burnt)
        elif etype == "warp_transition":
            to_state = str(data.get("to") or "").lower()
            if to_state:
                warp_transitions.append((ev_ts, to_state))

    hops_window = hop_ok_window + hop_fail_window
    hops_today = hop_ok_today + hop_fail_today
    success_rate = round((hop_ok_window / hops_window) * 100.0, 1) if hops_window > 0 else None

    avg_minutes_between: Optional[float] = None
    hop_ok_timestamps.sort()
    if len(hop_ok_timestamps) >= 2:
        gaps = [
            hop_ok_timestamps[i] - hop_ok_timestamps[i - 1]
            for i in range(1, len(hop_ok_timestamps))
            if hop_ok_timestamps[i] >= hop_ok_timestamps[i - 1]
        ]
        if gaps:
            avg_minutes_between = round((sum(gaps) / len(gaps)) / 60.0, 1)

    # Estimate connected duration from warp_transition events in window.
    tunnel_connected_s = 0.0
    warp_transitions.sort(key=lambda pair: pair[0])
    conn_start: Optional[float] = None
    for t_ev, state_name in warp_transitions:
        if state_name == "connected":
            if conn_start is None:
                conn_start = t_ev
        else:
            if conn_start is not None:
                tunnel_connected_s += max(0.0, t_ev - conn_start)
                conn_start = None
    if conn_start is not None:
        tunnel_connected_s += max(0.0, ts_now - conn_start)

    state_rot = int((state or {}).get("rotation_count", 0) or 0)
    guard_hops = int((guard_state or {}).get("hops", 0) or 0)
    guard_burnt = len((guard_state or {}).get("blacklist") or [])
    burnt_current = guard_burnt or (burnt_samples[-1] if burnt_samples else 0)
    burnt_peak = max(burnt_samples + [burnt_current]) if burnt_samples else burnt_current
    med = percentile(hop_durations, 50)
    p95 = percentile(hop_durations, 95)

    return {
        "hops_today": hops_today,
        "hops_window": hops_window,
        "hops_succeeded": hop_ok_window,
        "hops_failed": hop_fail_window,
        "hops_total": max(state_rot, guard_hops, hops_window),
        "hop_success_rate_pct": success_rate,
        "hop_median_s": round(med, 3) if med is not None else None,
        "hop_p95_s": round(p95, 3) if p95 is not None else None,
        "avg_minutes_between_hops": avg_minutes_between,
        "quota_hits_today": quota_today,
        "quota_hits_window": quota_window,
        "quota_hits_total": max(int((state or {}).get("quota_hits_total", 0) or 0), quota_window),
        "unique_egress_ips": len(unique_ips),
        "unique_prefixes": len(unique_prefixes),
        "colos": dict(sorted(colos.items(), key=lambda kv: kv[1], reverse=True)[:10]),
        "burnt_current": burnt_current,
        "burnt_peak": burnt_peak,
        "tunnel_connected_seconds": int(round(tunnel_connected_s)),
    }


def compute_usage(
    paths: Paths,
    *,
    history_store: Optional[HistoryStore] = None,
    config: Optional[ConfigResult] = None,
    days: int = 30,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute unified AI + routing usage and efficiency metrics."""
    ts_now = time.time() if now is None else now
    days = max(1, min(365, int(days)))
    store = history_store
    if store is None:
        retention = int(config.get("history", "retention_days", 30)) if config else 30
        store = HistoryStore(
            path=paths.history_file,
            enabled=True,
            retention_days=max(retention, days),
            writable=False,
            clock=lambda: ts_now,
        )
    events = store.read_events(since=ts_now - (days * 86400.0))
    state, _ = load_state(paths)
    guard_state = load_guard_state(paths.guard_state_file)

    opencode = read_opencode_usage(paths.opencode_db_file, days=days, now=ts_now)
    routing = read_routing_usage(events, state=state, guard_state=guard_state, days=days, now=ts_now)

    tok_win = int(opencode["window"]["tokens_total"])
    msg_win = int(opencode["window"]["messages"])
    hops_win = int(routing["hops_window"])
    quota_win = int(routing["quota_hits_window"])

    efficiency = {
        "tokens_per_hop": round(tok_win / hops_win) if hops_win > 0 else None,
        "messages_per_hop": round(msg_win / hops_win, 1) if hops_win > 0 else None,
        "quota_hits_per_100k_tokens": round((quota_win / tok_win) * 100000.0, 2) if tok_win > 0 else None,
    }

    return {
        "days": days,
        "generated_at": datetime.fromtimestamp(ts_now, tz=timezone.utc).replace(microsecond=0).isoformat(),
        "opencode": opencode,
        "routing": routing,
        "efficiency": efficiency,
    }


class UsageTracker:
    """Cached unified usage tracker keyed on (days, db mtime/size, history mtime/size)."""

    def __init__(
        self,
        paths: Paths,
        *,
        history_store: Optional[HistoryStore] = None,
        config: Optional[ConfigResult] = None,
        ttl_seconds: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.paths = paths
        self.history_store = history_store
        self.config = config
        self.ttl_seconds = max(1.0, float(ttl_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: Dict[int, Tuple[float, Tuple[Any, ...], Dict[str, Any]]] = {}

    def _sig(self, days: int) -> Tuple[Any, ...]:
        def _stat_pair(p: Path) -> Tuple[int, int]:
            try:
                st = p.stat()
                return st.st_mtime_ns, st.st_size
            except OSError:
                return 0, 0

        return (
            days,
            _stat_pair(self.paths.opencode_db_file),
            _stat_pair(self.paths.history_file),
            _stat_pair(self.paths.guard_state_file),
        )

    def get(self, days: int = 7, force: bool = False) -> Dict[str, Any]:
        days = max(1, min(365, int(days)))
        sig = self._sig(days)
        now = self._clock()
        with self._lock:
            cached = self._cache.get(days)
            if not force and cached is not None:
                cached_at, cached_sig, data = cached
                if cached_sig == sig and (now - cached_at) < self.ttl_seconds:
                    return data
        data = compute_usage(self.paths, history_store=self.history_store, config=self.config, days=days)
        with self._lock:
            self._cache[days] = (now, sig, data)
        return data


__all__ = [
    "UsageTracker",
    "compute_usage",
    "read_opencode_usage",
    "read_routing_usage",
]
