"""TOML config loader compatible with Python 3.9+.

On Python 3.11+ this delegates to the stdlib ``tomllib`` module. On Python 3.9
and 3.10 it uses a strict, documented subset parser supporting:

- Comments (``# ...``) and blank lines
- Table headers (``[section]``, ``[profiles.name]``) and dotted keys
- Basic double-quoted strings (with standard escapes) and literal single-quoted
  strings
- Booleans (``true`` / ``false``)
- Decimal integers and floats (with optional ``_`` separators and sign)
- Single-line and multi-line arrays

Unsupported TOML constructs (inline tables, triple-quoted strings, arrays of
tables, hex/oct/bin integers, datetimes, inf/nan) are rejected explicitly with
line-numbered errors rather than misparsed.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:  # Python 3.11+
    import tomllib as _tomllib  # type: ignore[import-not-found]
except ImportError:  # Python 3.9 / 3.10
    _tomllib = None  # type: ignore[assignment]


class TOMLDecodeError(ValueError):
    """TOML parse error with optional 1-indexed line number."""

    def __init__(self, msg: str, lineno: Optional[int] = None) -> None:
        self.raw_msg = msg
        self.lineno = lineno
        full = f"line {lineno}: {msg}" if lineno is not None else msg
        super().__init__(full)


_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_INT_RE = re.compile(r"^[+-]?(?:0|[1-9](?:_?[0-9])*)$")
_FLOAT_RE = re.compile(
    r"^[+-]?(?:0|[1-9](?:_?[0-9])*)(?:\.[0-9](?:_?[0-9])*(?:[eE][+-]?[0-9](?:_?[0-9])*)?|[eE][+-]?[0-9](?:_?[0-9])*)$"
)
_LINE_IN_ERR_RE = re.compile(r"\(at line (\d+)")


def _strip_comment(text: str) -> str:
    """Strip a trailing # comment outside of quoted strings."""
    in_quote: Optional[str] = None
    escaped = False
    for idx, ch in enumerate(text):
        if in_quote == '"':
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_quote = None
        elif in_quote == "'":
            if ch == "'":
                in_quote = None
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == "#":
                return text[:idx]
    return text


def _unescape_basic_string(raw: str, lineno: int) -> str:
    out: List[str] = []
    i = 0
    n = len(raw)
    escapes = {
        '"': '"',
        "\\": "\\",
        "b": "\b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
    }
    while i < n:
        ch = raw[i]
        if ch == "\\":
            if i + 1 >= n:
                raise TOMLDecodeError("unterminated escape sequence", lineno)
            nxt = raw[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
            elif nxt == "u":
                hex_part = raw[i + 2 : i + 6]
                if len(hex_part) != 4 or not all(c in "0123456789abcdefABCDEF" for c in hex_part):
                    raise TOMLDecodeError(f"invalid \\u escape: \\u{hex_part}", lineno)
                out.append(chr(int(hex_part, 16)))
                i += 6
            elif nxt == "U":
                hex_part = raw[i + 2 : i + 10]
                if len(hex_part) != 8 or not all(c in "0123456789abcdefABCDEF" for c in hex_part):
                    raise TOMLDecodeError(f"invalid \\U escape: \\U{hex_part}", lineno)
                code = int(hex_part, 16)
                if code > 0x10FFFF:
                    raise TOMLDecodeError(f"unicode scalar out of range: \\U{hex_part}", lineno)
                out.append(chr(code))
                i += 10
            else:
                raise TOMLDecodeError(f"unsupported escape sequence: \\{nxt}", lineno)
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _parse_key_parts(key_text: str, lineno: int) -> List[str]:
    """Parse a bare or dotted key (supporting quoted segments)."""
    parts: List[str] = []
    i = 0
    n = len(key_text)
    while i < n:
        while i < n and key_text[i] in " \t":
            i += 1
        if i >= n:
            raise TOMLDecodeError("empty key segment", lineno)
        ch = key_text[i]
        if ch == '"':
            end = i + 1
            escaped = False
            while end < n:
                c = key_text[end]
                if escaped:
                    escaped = False
                elif c == "\\":
                    escaped = True
                elif c == '"':
                    break
                end += 1
            if end >= n or key_text[end] != '"':
                raise TOMLDecodeError("unterminated quoted key", lineno)
            parts.append(_unescape_basic_string(key_text[i + 1 : end], lineno))
            i = end + 1
        elif ch == "'":
            end = key_text.find("'", i + 1)
            if end == -1:
                raise TOMLDecodeError("unterminated literal key", lineno)
            parts.append(key_text[i + 1 : end])
            i = end + 1
        else:
            start = i
            while i < n and key_text[i] not in ". \t":
                i += 1
            seg = key_text[start:i]
            if not _BARE_KEY_RE.match(seg):
                raise TOMLDecodeError(f"invalid bare key {seg!r}", lineno)
            parts.append(seg)
        while i < n and key_text[i] in " \t":
            i += 1
        if i < n:
            if key_text[i] != ".":
                raise TOMLDecodeError(f"unexpected character {key_text[i]!r} in key", lineno)
            i += 1
            if i >= n:
                raise TOMLDecodeError("trailing dot in key", lineno)
    if not parts:
        raise TOMLDecodeError("empty key", lineno)
    return parts


def _split_key_value(line: str, lineno: int) -> Tuple[str, str]:
    in_quote: Optional[str] = None
    escaped = False
    for idx, ch in enumerate(line):
        if in_quote == '"':
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_quote = None
        elif in_quote == "'":
            if ch == "'":
                in_quote = None
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == "=":
                return line[:idx].strip(), line[idx + 1 :].strip()
    raise TOMLDecodeError("expected '=' in key-value pair", lineno)


def _find_matching_bracket(lines: List[str], start_idx: int, start_col: int) -> Tuple[str, int]:
    """Collect a (possibly multi-line) array literal starting at '['."""
    buf: List[str] = []
    depth = 0
    in_quote: Optional[str] = None
    escaped = False

    idx = start_idx
    while idx < len(lines):
        raw = lines[idx]
        text = raw[start_col:] if idx == start_idx else raw
        pos = 0
        while pos < len(text):
            ch = text[pos]
            if in_quote == '"':
                buf.append(ch)
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_quote = None
            elif in_quote == "'":
                buf.append(ch)
                if ch == "'":
                    in_quote = None
            else:
                if ch == "#":
                    break
                if ch in ('"', "'"):
                    in_quote = ch
                    buf.append(ch)
                elif ch == "[":
                    depth += 1
                    buf.append(ch)
                elif ch == "]":
                    depth -= 1
                    buf.append(ch)
                    if depth == 0:
                        tail = _strip_comment(text[pos + 1 :]).strip()
                        if tail:
                            raise TOMLDecodeError(f"unexpected trailing content: {tail!r}", idx + 1)
                        return "".join(buf), idx
                else:
                    buf.append(ch)
            pos += 1
        buf.append("\n")
        idx += 1
    raise TOMLDecodeError("unterminated array", start_idx + 1)


def _split_array_items(inner: str, lineno: int) -> List[str]:
    items: List[str] = []
    buf: List[str] = []
    depth = 0
    in_quote: Optional[str] = None
    escaped = False
    for ch in inner:
        if in_quote == '"':
            buf.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_quote = None
        elif in_quote == "'":
            buf.append(ch)
            if ch == "'":
                in_quote = None
        else:
            if ch in ('"', "'"):
                in_quote = ch
                buf.append(ch)
            elif ch == "[":
                depth += 1
                buf.append(ch)
            elif ch == "]":
                depth -= 1
                if depth < 0:
                    raise TOMLDecodeError("unmatched ']'", lineno)
                buf.append(ch)
            elif ch == "," and depth == 0:
                token = "".join(buf).strip()
                if not token:
                    raise TOMLDecodeError("empty element in array", lineno)
                items.append(token)
                buf = []
            else:
                buf.append(ch)
    trailing = "".join(buf).strip()
    if trailing:
        items.append(trailing)
    return items


def _parse_scalar(raw: str, lineno: int) -> Any:
    s = raw.strip()
    if not s:
        raise TOMLDecodeError("empty value", lineno)
    if s.startswith('"""') or s.startswith("'''"):
        raise TOMLDecodeError("multiline strings are not supported in subset parser", lineno)
    if s.startswith("{"):
        raise TOMLDecodeError("inline tables are not supported in subset parser", lineno)
    if s.startswith('"'):
        end = 1
        escaped = False
        while end < len(s):
            c = s[end]
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                break
            end += 1
        if end >= len(s) or s[end] != '"':
            raise TOMLDecodeError("unterminated double-quoted string", lineno)
        if s[end + 1 :].strip():
            raise TOMLDecodeError(f"unexpected content after string: {s[end + 1 :].strip()!r}", lineno)
        return _unescape_basic_string(s[1:end], lineno)
    if s.startswith("'"):
        end = s.find("'", 1)
        if end == -1:
            raise TOMLDecodeError("unterminated literal string", lineno)
        if s[end + 1 :].strip():
            raise TOMLDecodeError(f"unexpected content after string: {s[end + 1 :].strip()!r}", lineno)
        return s[1:end]
    if s.startswith("["):
        if not s.endswith("]"):
            raise TOMLDecodeError("unterminated array", lineno)
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item, lineno) for item in _split_array_items(inner, lineno)]
    if s == "true":
        return True
    if s == "false":
        return False
    if s.lower() in ("inf", "+inf", "-inf", "nan", "+nan", "-nan"):
        raise TOMLDecodeError(f"unsupported special float {s!r}", lineno)
    if re.match(r"^0[xXoObB]", s):
        raise TOMLDecodeError(f"unsupported integer base {s!r}", lineno)
    if _INT_RE.match(s):
        return int(s.replace("_", ""))
    if _FLOAT_RE.match(s):
        return float(s.replace("_", ""))
    if re.match(r"^\d{4}-\d{2}-\d{2}", s) or re.match(r"^\d{2}:\d{2}:\d{2}", s):
        raise TOMLDecodeError(f"datetime/time literals are not supported: {s!r}", lineno)
    raise TOMLDecodeError(f"unsupported or invalid value {s!r}", lineno)


def _set_nested(root: Dict[str, Any], parts: List[str], value: Any, lineno: int) -> None:
    cur = root
    for seg in parts[:-1]:
        existing = cur.get(seg)
        if existing is None:
            nxt: Dict[str, Any] = {}
            cur[seg] = nxt
            cur = nxt
        elif isinstance(existing, dict):
            cur = existing
        else:
            raise TOMLDecodeError(f"cannot redefine non-table key {seg!r} as table", lineno)
    leaf = parts[-1]
    if leaf in cur:
        raise TOMLDecodeError(f"duplicate key {'.'.join(parts)!r}", lineno)
    cur[leaf] = value


def loads_subset(text: str) -> Dict[str, Any]:
    """Parse the documented sethop TOML subset (used on Python 3.9/3.10)."""
    root: Dict[str, Any] = {}
    current_table = root
    defined_tables = set()
    lines = text.splitlines()
    idx = 0
    while idx < len(lines):
        lineno = idx + 1
        raw = lines[idx]
        # Reject multiline triple-quoted strings cleanly
        stripped_leading = raw.lstrip()
        if not stripped_leading or stripped_leading.startswith("#"):
            idx += 1
            continue
        cleaned = _strip_comment(raw).strip()
        if not cleaned:
            idx += 1
            continue
        if cleaned.startswith("[["):
            raise TOMLDecodeError("arrays of tables ([[...]]) are not supported", lineno)
        if cleaned.startswith("["):
            if not cleaned.endswith("]"):
                raise TOMLDecodeError("unterminated table header", lineno)
            header = cleaned[1:-1].strip()
            parts = _parse_key_parts(header, lineno)
            table_key = tuple(parts)
            if table_key in defined_tables:
                raise TOMLDecodeError(f"duplicate table [{'.'.join(parts)}]", lineno)
            defined_tables.add(table_key)
            cur = root
            for seg in parts:
                existing = cur.get(seg)
                if existing is None:
                    nxt: Dict[str, Any] = {}
                    cur[seg] = nxt
                    cur = nxt
                elif isinstance(existing, dict):
                    cur = existing
                else:
                    raise TOMLDecodeError(f"cannot redefine key {seg!r} as table", lineno)
            current_table = cur
            idx += 1
            continue

        key_raw, val_raw = _split_key_value(cleaned, lineno)
        if not key_raw:
            raise TOMLDecodeError("missing key before '='", lineno)
        parts = _parse_key_parts(key_raw, lineno)
        if val_raw.startswith("["):
            eq_pos = raw.find("=")
            bracket_pos = raw.find("[", eq_pos + 1)
            array_text, end_idx = _find_matching_bracket(lines, idx, bracket_pos)
            value = _parse_scalar(array_text, lineno)
            _set_nested(current_table, parts, value, lineno)
            idx = end_idx + 1
            continue
        value = _parse_scalar(val_raw, lineno)
        _set_nested(current_table, parts, value, lineno)
        idx += 1
    return root


def loads(text: str) -> Dict[str, Any]:
    """Parse TOML text using stdlib tomllib (3.11+) or the strict subset parser."""
    if _tomllib is not None:
        try:
            data = _tomllib.loads(text)
            return dict(data) if isinstance(data, dict) else {}
        except _tomllib.TOMLDecodeError as exc:
            msg = str(exc)
            m = _LINE_IN_ERR_RE.search(msg)
            lineno = int(m.group(1)) if m else None
            raise TOMLDecodeError(msg, lineno=lineno) from exc
    return loads_subset(text)


def load_file(path: Path) -> Dict[str, Any]:
    text = Path(path).read_text(encoding="utf-8")
    return loads(text)


def using_stdlib() -> bool:
    return _tomllib is not None and sys.version_info >= (3, 11)


__all__ = [
    "TOMLDecodeError",
    "load_file",
    "loads",
    "loads_subset",
    "using_stdlib",
]
