"""FastAPI app for Agent View Web."""

import json
import time
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from .state import find_transcript, iter_jobs, live_worker_keys
from .telemetry import analyze_transcript

app = FastAPI(title="Agent View Web", docs_url=None, redoc_url=None)

STATIC_DIR = Path(__file__).parent / "static"

STALE_AFTER_MS = 5 * 60 * 1000  # working sessions older than this with no daemon worker → stopped

STATUS_BUCKETS = {
    "done": "completed",
    "completed": "completed",
    "failed": "failed",
    "error": "failed",
    "stopped": "stopped",
    "cancelled": "stopped",
    "canceled": "stopped",
    "active": "working",
    "busy": "working",
    "running": "working",
    "queued": "working",
    "working": "working",
    "waiting": "input",
    "ready": "ready",
    "pending_review": "ready",
}


def _derive_status(state: dict, live_keys: set[str], idle_ms: int | None) -> str:
    s = (state.get("state") or "").lower()
    tempo = (state.get("tempo") or "").lower()
    bucket = STATUS_BUCKETS.get(s)
    if not bucket:
        bucket = "working" if tempo == "active" else (s or "unknown")
    if bucket == "working":
        job_id = state.get("_job_id")
        session_id = state.get("sessionId")
        is_live = (job_id in live_keys) or (session_id in live_keys)
        if not is_live and (idle_ms is None or idle_ms > STALE_AFTER_MS):
            return "stopped"
    return bucket


def _now_ms() -> int:
    return int(time.time() * 1000)


def _parse_iso(value):
    if not value:
        return None
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    except (TypeError, ValueError):
        return None


def _session_row(state: dict, live_keys: set[str] | None = None) -> dict:
    job_id = state["_job_id"]
    updated_ms = _parse_iso(state.get("updatedAt"))
    created_ms = _parse_iso(state.get("createdAt"))
    idle_ms = (_now_ms() - updated_ms) if updated_ms else None
    duration_ms = (
        (updated_ms - created_ms) if (updated_ms and created_ms) else None
    )
    keys = live_keys if live_keys is not None else live_worker_keys()
    return {
        "id": job_id,
        "session_id": state.get("sessionId"),
        "name": state.get("name") or job_id,
        "intent": state.get("intent") or "",
        "detail": state.get("detail") or "",
        "status": _derive_status(state, keys, idle_ms),
        "raw_state": state.get("state"),
        "tempo": state.get("tempo"),
        "branch": state.get("worktreeBranch") or "",
        "cli_version": state.get("cliVersion"),
        "cwd": state.get("cwd"),
        "created_at": state.get("createdAt"),
        "updated_at": state.get("updatedAt"),
        "idle_ms": idle_ms,
        "duration_ms": duration_ms,
    }


def _augment_with_telemetry(row: dict, session_id: str) -> dict:
    tpath = find_transcript(session_id)
    if not tpath:
        return row
    tele = analyze_transcript(tpath)
    row.update(
        {
            "model": tele["model"],
            "tool_count": tele["tool_count"],
            "tokens_in": tele["tokens_in"],
            "tokens_out": tele["tokens_out"],
            "cache_read": tele["cache_read"],
            "cache_create": tele["cache_create"],
            "cost": tele["cost"],
        }
    )
    return row


@app.get("/api/sessions")
def list_sessions():
    rows = []
    live_keys = live_worker_keys()
    for state in iter_jobs():
        row = _session_row(state, live_keys)
        sid = state.get("sessionId")
        if sid:
            _augment_with_telemetry(row, sid)
        rows.append(row)
    rows.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
    counts = {"ready": 0, "input": 0, "working": 0, "completed": 0, "stopped": 0, "failed": 0}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"sessions": rows, "counts": counts, "as_of": _now_ms()}


@app.get("/api/sessions/{job_id}/postmortem")
def postmortem(job_id: str):
    target = None
    for state in iter_jobs():
        if state["_job_id"] == job_id:
            target = state
            break
    if not target:
        raise HTTPException(404, "Session not found")

    timeline = []
    tl_path = Path(target["_timeline_path"])
    if tl_path.exists():
        for line in tl_path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                timeline.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    telemetry: dict = {}
    sid = target.get("sessionId")
    if sid:
        tpath = find_transcript(sid)
        if tpath:
            telemetry = analyze_transcript(tpath)

    return {
        "row": _session_row(target),
        "timeline": timeline,
        "telemetry": telemetry,
    }


@app.get("/", response_class=HTMLResponse)
def index():
    index_path = STATIC_DIR / "index.html"
    return HTMLResponse(index_path.read_text())
