"""Discover and read background session state from ~/.claude/jobs."""

import json
from pathlib import Path
from typing import Iterator

CLAUDE_HOME = Path.home() / ".claude"
JOBS_DIR = CLAUDE_HOME / "jobs"
PROJECTS_DIR = CLAUDE_HOME / "projects"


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
