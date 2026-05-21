"""Unit tests for telemetry parsing: mtime cache and per-message cost."""

import json

from agent_view_web import telemetry
from agent_view_web.pricing import RATES


def _write_transcript(path, messages):
    with path.open("w") as f:
        for m in messages:
            f.write(json.dumps(m) + "\n")


def test_cache_keyed_on_mtime_returns_same_object(tmp_path):
    telemetry.clear_cache()
    p = tmp_path / "t.jsonl"
    _write_transcript(p, [
        {"type": "user", "message": {"role": "user", "content": "hi"}, "timestamp": "2026-05-21T00:00:00Z"},
    ])
    a = telemetry.analyze_transcript(p)
    b = telemetry.analyze_transcript(p)
    assert a is b  # same cached object, no reparse


def test_cache_invalidates_on_change(tmp_path):
    import os
    telemetry.clear_cache()
    p = tmp_path / "t.jsonl"
    _write_transcript(p, [
        {"type": "user", "message": {"role": "user", "content": "first"}, "timestamp": "2026-05-21T00:00:00Z"},
    ])
    a = telemetry.analyze_transcript(p)
    assert a["user_messages"] == 1
    # rewrite with an extra message — bump mtime to force cache miss
    _write_transcript(p, [
        {"type": "user", "message": {"role": "user", "content": "first"}, "timestamp": "2026-05-21T00:00:00Z"},
        {"type": "user", "message": {"role": "user", "content": "second"}, "timestamp": "2026-05-21T00:00:01Z"},
    ])
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    b = telemetry.analyze_transcript(p)
    assert b is not a
    assert b["user_messages"] == 2


def test_per_message_cost_uses_each_messages_model(tmp_path):
    """Cost must equal sum of per-message costs, even when model switches."""
    telemetry.clear_cache()
    p = tmp_path / "t.jsonl"
    opus_rate = RATES["claude-opus-4-7"]
    haiku_rate = RATES["claude-haiku-4-5"]
    _write_transcript(p, [
        {"type": "user", "message": {"role": "user", "content": "hi"}, "timestamp": "2026-05-21T00:00:00Z"},
        {"type": "assistant", "message": {
            "role": "assistant", "model": "claude-opus-4-7", "content": [],
            "usage": {"input_tokens": 1_000_000, "output_tokens": 0,
                      "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
        }, "timestamp": "2026-05-21T00:00:01Z"},
        {"type": "assistant", "message": {
            "role": "assistant", "model": "claude-haiku-4-5", "content": [],
            "usage": {"input_tokens": 1_000_000, "output_tokens": 0,
                      "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
        }, "timestamp": "2026-05-21T00:00:02Z"},
    ])
    result = telemetry.analyze_transcript(p)
    expected = round(opus_rate[0] + haiku_rate[0], 4)  # 15.0 + 0.80 == 15.80
    assert result["cost"] == expected
    assert result["models_used"] == ["claude-opus-4-7", "claude-haiku-4-5"]
    # 'model' is the most recently seen one (kept for backwards compat)
    assert result["model"] == "claude-haiku-4-5"


def test_missing_path_returns_zero(tmp_path):
    telemetry.clear_cache()
    result = telemetry.analyze_transcript(tmp_path / "nope.jsonl")
    assert result["tool_count"] == 0
    assert result["cost"] == 0.0
    assert result["model"] is None
