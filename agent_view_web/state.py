"""Discover and read background session state from ~/.claude/jobs.

Set ``AGENT_VIEW_CLAUDE_HOME`` to point the dashboard at a different state
directory — handy for screenshots, demos, or running against a snapshot.
"""

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path


def _claude_home() -> Path:
    override = os.environ.get("AGENT_VIEW_CLAUDE_HOME")
    return Path(override).expanduser() if override else Path.home() / ".claude"


CLAUDE_HOME = _claude_home()
JOBS_DIR = CLAUDE_HOME / "jobs"
PROJECTS_DIR = CLAUDE_HOME / "projects"
DAEMON_STATUS = CLAUDE_HOME / "daemon.status.json"

# Session whose state.json says "working" but the supervisor has no live worker
# for it (after sleep, daemon restart, etc.) is demoted to "stopped" if its last
# update is older than this. Override at startup via AGENT_VIEW_STALE_MS.
STALE_AFTER_MS = int(os.environ.get("AGENT_VIEW_STALE_MS", 5 * 60 * 1000))


_TRANSCRIPT_INDEX: dict[str, Path] = {}
_TRANSCRIPT_INDEX_STAMP: float = 0.0


def read_daemon_status() -> dict | None:
    if not DAEMON_STATUS.exists():
        return None
    try:
        return json.loads(DAEMON_STATUS.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def live_worker_keys() -> set[str]:
    """Return the set of session/job identifiers the supervisor reports as live workers."""
    status = read_daemon_status()
    if not status:
        return set()
    workers = status.get("workers") or {}
    if not isinstance(workers, dict):
        return set()
    keys: set[str] = set()
    for key, val in workers.items():
        keys.add(str(key))
        if isinstance(val, dict):
            for k in ("sessionId", "jobId", "daemonShort", "id"):
                v = val.get(k)
                if v:
                    keys.add(str(v))
    return keys


def iter_jobs() -> Iterator[dict]:
    if not JOBS_DIR.exists():
        return
    for d in sorted(JOBS_DIR.iterdir()):
        if not d.is_dir():
            continue
        sp = d / "state.json"
        if not sp.exists():
            continue
        try:
            state = json.loads(sp.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        state["_job_id"] = d.name
        state["_state_path"] = str(sp)
        state["_job_dir"] = str(d)
        state["_timeline_path"] = str(d / "timeline.jsonl")
        yield state


def _rebuild_transcript_index() -> None:
    """Walk projects dir once and cache session_id -> transcript path."""
    global _TRANSCRIPT_INDEX, _TRANSCRIPT_INDEX_STAMP
    index: dict[str, Path] = {}
    if PROJECTS_DIR.exists():
        for pd in PROJECTS_DIR.iterdir():
            if not pd.is_dir():
                continue
            try:
                for entry in pd.iterdir():
                    if entry.suffix == ".jsonl":
                        index[entry.stem] = entry
            except OSError:
                continue
    _TRANSCRIPT_INDEX = index
    _TRANSCRIPT_INDEX_STAMP = time.time()


def find_transcript(session_id: str) -> Path | None:
    if not session_id:
        return None
    cached = _TRANSCRIPT_INDEX.get(session_id)
    if cached and cached.exists():
        return cached
    # On miss, rebuild — but at most every 5 seconds.
    if time.time() - _TRANSCRIPT_INDEX_STAMP > 5:
        _rebuild_transcript_index()
        cached = _TRANSCRIPT_INDEX.get(session_id)
        if cached and cached.exists():
            return cached
    return None


def request_stop(job_id: str) -> bool:
    """Drop a STOP sentinel in the job directory.

    The supervisor watches its job directories and stops a session when this
    file appears. Returns True if the sentinel was written.
    """
    if not job_id:
        return False
    d = JOBS_DIR / job_id
    if not d.is_dir():
        return False
    try:
        (d / "STOP").write_text(json.dumps({"requestedAt": time.time()}))
        return True
    except OSError:
        return False
