"""Parse a Claude Code transcript jsonl for telemetry and tool history.

Parses are memoized by (path, mtime_ns, size) so a steady-state poll of
``/api/sessions`` does a stat per session, not a full re-read.
"""

import json
from pathlib import Path

from .pricing import cost_for

FILE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

_CACHE: dict[tuple[str, int, int], dict] = {}
_CACHE_MAX = 256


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


def _parse(path: Path) -> dict:
    out = _empty()
    tool_calls: list[dict] = []
    files_touched: set[str] = set()
    models_seen: list[str] = []
    cost_total = 0.0

    with path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue

            ts = ev.get("timestamp")
            if ts:
                if out["first_ts"] is None:
                    out["first_ts"] = ts
                out["last_ts"] = ts

            msg = ev.get("message")
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")

            if role == "user":
                out["user_messages"] += 1
                continue
            if role != "assistant":
                continue

            out["assistant_messages"] += 1
            model = msg.get("model")
            if model:
                out["model"] = model
                if model not in models_seen:
                    models_seen.append(model)

            usage = msg.get("usage") or {}
            m_in = int(usage.get("input_tokens", 0) or 0)
            m_out = int(usage.get("output_tokens", 0) or 0)
            m_cw = int(usage.get("cache_creation_input_tokens", 0) or 0)
            m_cr = int(usage.get("cache_read_input_tokens", 0) or 0)
            out["tokens_in"] += m_in
            out["tokens_out"] += m_out
            out["cache_create"] += m_cw
            out["cache_read"] += m_cr
            cost_total += cost_for(model, m_in, m_out, m_cw, m_cr)

            for block in msg.get("content", []) or []:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                name = block.get("name", "")
                inp = block.get("input") or {}
                tool_calls.append(
                    {"ts": ts, "name": name, "summary": _short_input(name, inp)}
                )
                if name in FILE_TOOLS and isinstance(inp, dict):
                    fp = inp.get("file_path")
                    if fp:
                        files_touched.add(fp)

    out["tool_calls"] = tool_calls
    out["tool_count"] = len(tool_calls)
    out["files_touched"] = sorted(files_touched)
    out["models_used"] = models_seen
    out["cost"] = round(cost_total, 4)
    return out


def analyze_transcript(path: Path) -> dict:
    """Parse a transcript JSONL. Memoized by (path, mtime, size)."""
    if not path or not path.exists():
        return _empty()
    try:
        st = path.stat()
    except OSError:
        return _empty()
    key = (str(path), st.st_mtime_ns, st.st_size)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)))
    result = _parse(path)
    _CACHE[key] = result
    return result


def clear_cache() -> None:
    _CACHE.clear()
