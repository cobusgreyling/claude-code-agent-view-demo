"""Parse a Claude Code transcript jsonl for telemetry and tool history.

Tail-parser: per path we keep running totals plus the byte offset of the last
fully consumed line. On the next call we stat the file and only read the
appended bytes. If the file shrinks or its mtime moves backwards (truncation /
rotation), the running state is discarded and we re-parse from zero.

A partial trailing line (no terminating ``\\n``) is left for the next call so
mid-write events do not produce a corrupt parse.
"""

import json
import logging
from pathlib import Path

from .pricing import cost_for

log = logging.getLogger("agent_view_web")

FILE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

_STATE: dict[str, dict] = {}
_STATE_MAX = 256


def _new_running() -> dict:
    return {
        "model": None,
        "tokens_in": 0,
        "tokens_out": 0,
        "cache_create": 0,
        "cache_read": 0,
        "tool_calls": [],
        "files_touched": set(),
        "first_ts": None,
        "last_ts": None,
        "assistant_messages": 0,
        "user_messages": 0,
        "models_seen": [],
        "cost_raw": 0.0,
    }


def _empty() -> dict:
    return {
        "model": None,
        "tokens_in": 0,
        "tokens_out": 0,
        "cache_create": 0,
        "cache_read": 0,
        "tool_count": 0,
        "tool_calls": [],
        "files_touched": [],
        "cost": 0.0,
        "first_ts": None,
        "last_ts": None,
        "assistant_messages": 0,
        "user_messages": 0,
        "models_used": [],
    }


def _snapshot(r: dict) -> dict:
    return {
        "model": r["model"],
        "tokens_in": r["tokens_in"],
        "tokens_out": r["tokens_out"],
        "cache_create": r["cache_create"],
        "cache_read": r["cache_read"],
        "tool_count": len(r["tool_calls"]),
        "tool_calls": list(r["tool_calls"]),
        "files_touched": sorted(r["files_touched"]),
        "cost": round(r["cost_raw"], 4),
        "first_ts": r["first_ts"],
        "last_ts": r["last_ts"],
        "assistant_messages": r["assistant_messages"],
        "user_messages": r["user_messages"],
        "models_used": list(r["models_seen"]),
    }


def _short_input(name: str, inp: dict) -> str:
    if not isinstance(inp, dict):
        return ""
    if name in FILE_TOOLS or name == "Read":
        return inp.get("file_path", "")
    if name == "Bash":
        cmd = inp.get("command", "")
        return cmd if len(cmd) <= 120 else cmd[:117] + "..."
    if name == "Grep":
        return f'{inp.get("pattern", "")}  in {inp.get("path", ".")}'
    if name == "Glob":
        return inp.get("pattern", "")
    if name == "WebFetch":
        return inp.get("url", "")
    if name == "Task":
        return inp.get("description", "")
    return ""


def _consume_event(ev: dict, r: dict) -> None:
    ts = ev.get("timestamp")
    if ts:
        if r["first_ts"] is None:
            r["first_ts"] = ts
        r["last_ts"] = ts

    msg = ev.get("message")
    if not isinstance(msg, dict):
        return
    role = msg.get("role")

    if role == "user":
        r["user_messages"] += 1
        return
    if role != "assistant":
        return

    r["assistant_messages"] += 1
    model = msg.get("model")
    if model:
        r["model"] = model
        if model not in r["models_seen"]:
            r["models_seen"].append(model)

    usage = msg.get("usage") or {}
    m_in = int(usage.get("input_tokens", 0) or 0)
    m_out = int(usage.get("output_tokens", 0) or 0)
    m_cw = int(usage.get("cache_creation_input_tokens", 0) or 0)
    m_cr = int(usage.get("cache_read_input_tokens", 0) or 0)
    r["tokens_in"] += m_in
    r["tokens_out"] += m_out
    r["cache_create"] += m_cw
    r["cache_read"] += m_cr
    r["cost_raw"] += cost_for(model, m_in, m_out, m_cw, m_cr)

    for block in msg.get("content", []) or []:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        name = block.get("name", "")
        inp = block.get("input") or {}
        r["tool_calls"].append({"ts": ts, "name": name, "summary": _short_input(name, inp)})
        if name in FILE_TOOLS and isinstance(inp, dict):
            fp = inp.get("file_path")
            if fp:
                r["files_touched"].add(fp)


def _read_tail(path: Path, start_offset: int, running: dict) -> int:
    """Append-parse from ``start_offset``. Returns the new offset; a partial
    trailing line (no newline) is left unconsumed."""
    with path.open() as f:
        f.seek(start_offset)
        while True:
            pos = f.tell()
            line = f.readline()
            if not line:
                return pos
            if not line.endswith("\n"):
                f.seek(pos)
                return pos
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            _consume_event(ev, running)


def analyze_transcript(path: Path) -> dict:
    """Return parsed telemetry. Cached by (mtime, size); tail-parses on growth."""
    if not path or not path.exists():
        return _empty()
    try:
        st = path.stat()
    except OSError:
        return _empty()

    key = str(path)
    entry = _STATE.get(key)

    if entry and entry["size"] == st.st_size and entry["mtime_ns"] == st.st_mtime_ns:
        return entry["snapshot"]

    rotated = (
        entry is None
        or st.st_size < entry["size"]
        or st.st_mtime_ns < entry["mtime_ns"]
    )
    if rotated:
        entry = {
            "running": _new_running(),
            "offset": 0,
            "size": 0,
            "mtime_ns": 0,
            "snapshot": _empty(),
        }
        _STATE[key] = entry
        if len(_STATE) > _STATE_MAX:
            _STATE.pop(next(iter(_STATE)))

    if st.st_size > entry["offset"]:
        try:
            entry["offset"] = _read_tail(path, entry["offset"], entry["running"])
        except OSError as exc:
            log.warning("transcript %s read failed: %s", path, exc)
            return _snapshot(entry["running"])

    entry["size"] = st.st_size
    entry["mtime_ns"] = st.st_mtime_ns
    entry["snapshot"] = _snapshot(entry["running"])
    return entry["snapshot"]


def clear_cache() -> None:
    _STATE.clear()
