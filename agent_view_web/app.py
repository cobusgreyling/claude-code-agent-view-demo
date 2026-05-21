"""FastAPI app for Agent View Web."""

import asyncio
import hmac
import json
import os
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from . import state as state_mod
from .state import find_transcript, iter_jobs, live_worker_keys, request_stop
from .telemetry import analyze_transcript

app = FastAPI(title="Agent View Web", docs_url=None, redoc_url=None)

STATIC_DIR = Path(__file__).parent / "static"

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


# ---------------------------------------------------------------------------
# Auth
#
# If AGENT_VIEW_TOKEN is set in the environment, every /api/* request and the
# index page must present the token via either:
#   - Authorization: Bearer <token>
#   - ?token=<token> query param (needed for EventSource / SSE which can't set
#     custom headers)
# If the env var is unset, the dashboard is open — fine for 127.0.0.1, but
# __main__.py refuses to bind to a non-loopback address without it.
# ---------------------------------------------------------------------------

def _expected_token() -> str:
    return os.environ.get("AGENT_VIEW_TOKEN", "")


def require_token(request: Request) -> None:
    expected = _expected_token()
    if not expected:
        return
    presented = ""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        presented = auth[7:].strip()
    if not presented:
        presented = request.query_params.get("token", "")
    if not presented or not hmac.compare_digest(presented, expected):
        raise HTTPException(status_code=401, detail="Unauthorized")


# ---------------------------------------------------------------------------
# Row construction
# ---------------------------------------------------------------------------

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
        if not is_live and (idle_ms is None or idle_ms > state_mod.STALE_AFTER_MS):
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


def _session_row(state: dict, live_keys: set[str]) -> dict:
    job_id = state["_job_id"]
    updated_ms = _parse_iso(state.get("updatedAt"))
    created_ms = _parse_iso(state.get("createdAt"))
    idle_ms = (_now_ms() - updated_ms) if updated_ms else None
    duration_ms = (updated_ms - created_ms) if (updated_ms and created_ms) else None
    return {
        "id": job_id,
        "session_id": state.get("sessionId"),
        "name": state.get("name") or job_id,
        "intent": state.get("intent") or "",
        "detail": state.get("detail") or "",
        "status": _derive_status(state, live_keys, idle_ms),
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
            "models_used": tele.get("models_used", []),
        }
    )
    return row


def _collect_rows() -> list[dict]:
    live_keys = live_worker_keys()
    rows = []
    for st in iter_jobs():
        row = _session_row(st, live_keys)
        sid = st.get("sessionId")
        if sid:
            _augment_with_telemetry(row, sid)
        rows.append(row)
    rows.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
    return rows


def _apply_filters(rows: list[dict], status: str | None, since: str | None, branch: str | None) -> list[dict]:
    out = rows
    if status:
        wanted = {s.strip().lower() for s in status.split(",") if s.strip()}
        out = [r for r in out if r["status"] in wanted]
    if since:
        try:
            since_ms = int(datetime.fromisoformat(since.replace("Z", "+00:00")).timestamp() * 1000)
        except (TypeError, ValueError):
            since_ms = None
        if since_ms is not None:
            out = [r for r in out if (_parse_iso(r.get("updated_at")) or 0) >= since_ms]
    if branch:
        b = branch.lower()
        out = [r for r in out if b in (r.get("branch") or "").lower()]
    return out


def _counts(rows: list[dict]) -> dict[str, int]:
    counts = {"ready": 0, "input": 0, "working": 0, "completed": 0, "stopped": 0, "failed": 0}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return counts


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/sessions", dependencies=[Depends(require_token)])
def list_sessions(
    status: str | None = Query(None, description="Comma-separated status filter"),
    since: str | None = Query(None, description="ISO8601; only rows updated at/after"),
    branch: str | None = Query(None, description="Substring match on worktree branch"),
):
    rows = _apply_filters(_collect_rows(), status, since, branch)
    return {"sessions": rows, "counts": _counts(rows), "as_of": _now_ms()}


@app.get("/api/sessions/{job_id}/postmortem", dependencies=[Depends(require_token)])
def postmortem(job_id: str):
    target = None
    for st in iter_jobs():
        if st["_job_id"] == job_id:
            target = st
            break
    if not target:
        raise HTTPException(404, "Session not found")

    timeline: list[dict] = []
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
        "row": _session_row(target, live_worker_keys()),
        "timeline": timeline,
        "telemetry": telemetry,
    }


@app.post("/api/sessions/{job_id}/stop", dependencies=[Depends(require_token)])
def stop_session(job_id: str):
    if not request_stop(job_id):
        raise HTTPException(404, "Session not found")
    return {"ok": True, "job_id": job_id}


@app.get("/api/summary", dependencies=[Depends(require_token)])
def summary():
    rows = _collect_rows()
    by_day: dict[str, float] = defaultdict(float)
    by_branch: dict[str, float] = defaultdict(float)
    by_model: dict[str, float] = defaultdict(float)
    by_cwd: dict[str, float] = defaultdict(float)
    total = 0.0
    for r in rows:
        c = r.get("cost") or 0
        total += c
        day = (r.get("updated_at") or "")[:10]
        if day:
            by_day[day] += c
        if r.get("branch"):
            by_branch[r["branch"]] += c
        if r.get("model"):
            by_model[r["model"]] += c
        if r.get("cwd"):
            by_cwd[r["cwd"]] += c

    def _sorted(d: dict[str, float]) -> list[dict]:
        return [
            {"key": k, "cost": round(v, 4)}
            for k, v in sorted(d.items(), key=lambda kv: kv[1], reverse=True)
            if v > 0
        ]

    return {
        "total_cost": round(total, 4),
        "session_count": len(rows),
        "counts": _counts(rows),
        "by_day": _sorted(by_day),
        "by_branch": _sorted(by_branch),
        "by_model": _sorted(by_model),
        "by_cwd": _sorted(by_cwd),
        "as_of": _now_ms(),
    }


@app.get("/api/sessions/stream", dependencies=[Depends(require_token)])
async def sessions_stream(request: Request, interval: float = 2.5):
    """Server-sent events: pushes the same payload as /api/sessions every `interval` seconds."""

    async def gen():
        last_payload = None
        while True:
            if await request.is_disconnected():
                return
            rows = _collect_rows()
            payload = {"sessions": rows, "counts": _counts(rows), "as_of": _now_ms()}
            blob = json.dumps(payload, default=str)
            if blob != last_payload:
                last_payload = blob
                yield f"data: {blob}\n\n"
            await asyncio.sleep(max(0.25, float(interval)))

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_token)])
def index():
    return HTMLResponse((STATIC_DIR / "index.html").read_text())


@app.exception_handler(HTTPException)
async def http_exc_handler(_request: Request, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
