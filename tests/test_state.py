"""Unit tests for state.py — job-id validation, STOP sentinel safety, lazy stale."""

import os

from agent_view_web import state


def test_is_valid_job_id_accepts_typical_shapes():
    assert state.is_valid_job_id("a1b2c3d4")
    assert state.is_valid_job_id("A_b-1")
    assert state.is_valid_job_id("0abc")


def test_is_valid_job_id_rejects_traversal_and_punctuation():
    for bad in ("", "..", "../etc", "abc..xyz", "abc/xyz", "abc def", ".hidden", "-leading"):
        assert not state.is_valid_job_id(bad), bad


def test_request_stop_rejects_invalid_job_id(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_VIEW_CLAUDE_HOME", str(tmp_path))
    import importlib
    importlib.reload(state)
    jobs = tmp_path / "jobs" / "good"
    jobs.mkdir(parents=True)
    assert state.request_stop("../escape") is False
    # nothing written outside the jobs dir
    assert not (tmp_path / "STOP").exists()
    assert not (tmp_path.parent / "STOP").exists()


def test_request_stop_writes_atomically(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_VIEW_CLAUDE_HOME", str(tmp_path))
    import importlib
    importlib.reload(state)
    job_dir = tmp_path / "jobs" / "abcd1234"
    job_dir.mkdir(parents=True)
    assert state.request_stop("abcd1234") is True
    stop = job_dir / "STOP"
    assert stop.exists()
    # No leftover tmp files from the rename dance.
    leftovers = [p for p in job_dir.iterdir() if p.name.startswith(".STOP.")]
    assert leftovers == []


def test_stale_after_ms_reads_env_each_call(monkeypatch):
    monkeypatch.setenv("AGENT_VIEW_STALE_MS", "12345")
    assert state.stale_after_ms() == 12345
    monkeypatch.setenv("AGENT_VIEW_STALE_MS", "99999")
    assert state.stale_after_ms() == 99999


def test_stale_after_ms_falls_back_on_bad_value(monkeypatch):
    monkeypatch.setenv("AGENT_VIEW_STALE_MS", "not-a-number")
    assert state.stale_after_ms() == 5 * 60 * 1000


def test_request_stop_handles_unknown_job(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_VIEW_CLAUDE_HOME", str(tmp_path))
    import importlib
    importlib.reload(state)
    (tmp_path / "jobs").mkdir(parents=True)
    assert state.request_stop("missing1234") is False
    # Re-stat the dir — no stray files.
    assert os.listdir(tmp_path / "jobs") == []
