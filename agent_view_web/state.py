"""Discover and read background session state from ~/.claude/jobs.

Set ``AGENT_VIEW_CLAUDE_HOME`` to point the dashboard at a different state
directory — handy for screenshots, demos, or running against a snapshot.
"""

import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

log = logging.getLogger("agent_view_web")

# A job id is the on-disk directory name under ~/.claude/jobs/. Restrict to the
# shape Claude Code produces so a request like "../etc" can never escape JOBS_DIR
# via path joining.
_VALID_JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def is_valid_job_id(job_id: str) -> bool:
    return bool(job_id) and bool(_VALID_JOB_ID.match(job_id))


def _claude_home() -> Path:
    override = os.environ.get("AGENT_VIEW_CLAUDE_HOME")
    return Path(override).expanduser() if override else Path.home() / ".claude"


CLAUDE_HOME = _claude_home()
JOBS_DIR = CLAUDE_HOME / "jobs"
PROJECTS_DIR = CLAUDE_HOME / "projects"
DAEMON_STATUS = CLAUDE_HOME / "daemon.status.json"


def stale_after_ms() -> int:
    """Read at call time so ``AGENT_VIEW_STALE_MS`` set after import still applies."""
    try:
        return int(os.environ.get("AGENT_VIEW_STALE_MS", 5 * 60 * 1000))
    except ValueError:
        return 5 * 60 * 1000


# Back-compat constant for any external caller still reading the symbol.
STALE_AFTER_MS = stale_after_ms()


_TRANSCRIPT_INDEX: dict[str, Path] = {}
_TRANSCRIPT_INDEX_MTIMES: dict[Path, float] = {}


def read_daemon_status() -> dict | None:
    if not DAEMON_STATUS.exists():
        return None
    try:
        return json.loads(DAEMON_STATUS.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("daemon.status.json unreadable: %s", exc)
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
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("skipping %s: %s", sp, exc)
            continue
        state["_job_id"] = d.name
        state["_state_path"] = str(sp)
        state["_job_dir"] = str(d)
        state["_timeline_path"] = str(d / "timeline.jsonl")
        yield state


def _refresh_transcript_index() -> None:
    """Rescan only project dirs whose mtime changed since last visit."""
    if not PROJECTS_DIR.exists():
        return
    try:
        project_dirs = [p for p in PROJECTS_DIR.iterdir() if p.is_dir()]
    except OSError:
        return
    for pd in project_dirs:
        try:
            mtime = pd.stat().st_mtime
        except OSError:
            continue
        if _TRANSCRIPT_INDEX_MTIMES.get(pd) == mtime:
            continue
        try:
            for entry in pd.iterdir():
                if entry.suffix == ".jsonl":
                    _TRANSCRIPT_INDEX[entry.stem] = entry
        except OSError:
            continue
        _TRANSCRIPT_INDEX_MTIMES[pd] = mtime


def find_transcript(session_id: str) -> Path | None:
    if not session_id:
        return None
    cached = _TRANSCRIPT_INDEX.get(session_id)
    if cached and cached.exists():
        return cached
    _refresh_transcript_index()
    cached = _TRANSCRIPT_INDEX.get(session_id)
    if cached and cached.exists():
        return cached
    return None


def request_stop(job_id: str) -> bool:
    """Drop a STOP sentinel in the job directory, atomically.

    The supervisor watches its job directories and stops a session when this
    file appears. Returns True if the sentinel was written.
    """
    if not is_valid_job_id(job_id):
        return False
    d = JOBS_DIR / job_id
    if not d.is_dir():
        return False
    final = d / "STOP"
    payload = json.dumps({"requestedAt": time.time()})
    try:
        fd, tmp = tempfile.mkstemp(prefix=".STOP.", dir=str(d))
        with os.fdopen(fd, "w") as f:
            f.write(payload)
        os.replace(tmp, final)
        return True
    except OSError as exc:
        log.warning("could not write STOP for %s: %s", job_id, exc)
        return False
