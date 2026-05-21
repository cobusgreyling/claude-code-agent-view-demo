"""Parse a Claude Code transcript jsonl for telemetry and tool history."""

import json
from pathlib import Path

from .pricing import cost_for

FILE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def _short_input(name: str, inp: dict) -> str:
    if not isinstance(inp, dict):
        return ""
    if name in FILE_TOOLS:
        return inp.get("file_path", "")
    if name == "Read":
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


def analyze_transcript(path: Path) -> dict:
    empty = {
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
    }
    if not path or not path.exists():
        return empty

    tool_calls: list[dict] = []
    tokens_in = 0
    tokens_out = 0
    cache_create = 0
    cache_read = 0
    files_touched: set[str] = set()
    model = None
    first_ts = None
    last_ts = None
    assistant_messages = 0
    user_messages = 0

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
                if first_ts is None:
                    first_ts = ts
                last_ts = ts

            msg = ev.get("message")
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")

            if role == "user":
                user_messages += 1
            elif role == "assistant":
                assistant_messages += 1
                if msg.get("model"):
                    model = msg["model"]
                usage = msg.get("usage") or {}
                tokens_in += int(usage.get("input_tokens", 0) or 0)
                tokens_out += int(usage.get("output_tokens", 0) or 0)
                cache_create += int(usage.get("cache_creation_input_tokens", 0) or 0)
                cache_read += int(usage.get("cache_read_input_tokens", 0) or 0)
                for block in msg.get("content", []) or []:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_use":
                        name = block.get("name", "")
                        inp = block.get("input") or {}
                        tool_calls.append(
                            {
                                "ts": ts,
                                "name": name,
                                "summary": _short_input(name, inp),
                            }
                        )
                        if name in FILE_TOOLS and isinstance(inp, dict):
                            fp = inp.get("file_path")
                            if fp:
                                files_touched.add(fp)

    return {
        "model": model,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cache_create": cache_create,
        "cache_read": cache_read,
        "tool_count": len(tool_calls),
        "tool_calls": tool_calls,
        "files_touched": sorted(files_touched),
        "cost": cost_for(model, tokens_in, tokens_out, cache_create, cache_read),
        "first_ts": first_ts,
        "last_ts": last_ts,
        "assistant_messages": assistant_messages,
        "user_messages": user_messages,
    }
