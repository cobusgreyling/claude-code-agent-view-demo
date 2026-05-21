"""Discover and read background session state from ~/.claude/jobs.

Set ``AGENT_VIEW_CLAUDE_HOME`` to point the dashboard at a different state
directory — handy for screenshots, demos, or running against a snapshot.
"""

import json
import os
from pathlib import Path
from typing import Iterator


def _claude_home() -> Path:
    override = os.environ.get("AGENT_VIEW_CLAUDE_HOME")
    return Path(override).expanduser() if override else Path.home() / ".claude"


CLAUDE_HOME = _claude_home()
JOBS_DIR = CLAUDE_HOME / "jobs"
PROJECTS_DIR = CLAUDE_HOME / "projects"
DAEMON_STATUS = CLAUDE_HOME / "daemon.status.json"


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
        state["_timeline_path"] = str(d / "timeline.jsonl")
        yield state


def find_transcript(session_id: str) -> Path | None:
    if not session_id or not PROJECTS_DIR.exists():
        return None
    for pd in PROJECTS_DIR.iterdir():
        if not pd.is_dir():
            continue
        candidate = pd / f"{session_id}.jsonl"
        if candidate.exists():
            return candidate
    return None
