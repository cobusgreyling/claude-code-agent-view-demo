"""FastAPI app for Agent View Web."""

import asyncio
import hmac
import json
import logging
import os
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from . import archive
from . import state as state_mod
from .state import (
    find_transcript,
    is_valid_job_id,
    iter_jobs,
    live_worker_keys,
    request_stop,
)
from .telemetry import analyze_transcript

log = logging.getLogger("agent_view_web")

STATIC_DIR = Path(__file__).parent / "static"
_INDEX_HTML: str | None = None  # cached on lifespan startup


def _load_index_html() -> str:
    p = STATIC_DIR / "index.html"
    try:
        return p.read_text()
    except OSError as exc:
        log.warning("index.html unreadable at %s: %s", p, exc)
        return "<!doctype html><title>Agent View Web</title><p>index.html missing</p>"


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    global _INDEX_HTML
    _INDEX_HTML = _load_index_html()
    yield


app = FastAPI(title="Agent View Web", docs_url=None, redoc_url=None, lifespan=_lifespan)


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

DEFAULT_LIMIT = 500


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
        if not is_live and (idle_ms is None or idle_ms > state_mod.stale_after_ms()):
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
    live_ids: set[str] = set()
    for st in iter_jobs():
        row = _session_row(st, live_keys)
        sid = st.get("sessionId")
        if sid:
            _augment_with_telemetry(row, sid)
        row["archived"] = False
        archive.observe_row(st, row)
        rows.append(row)
        live_ids.add(row["id"])
    for arow in archive.iter_archived_rows(live_ids):
        rows.append(arow)
    rows.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
    return rows


# ---------------------------------------------------------------------------
# Snapshot cache: keeps the cost of /api/sessions bounded when SSE has several
# subscribers. One filesystem walk per TTL window, fanned out to every caller.
# ---------------------------------------------------------------------------

_SNAPSHOT_LOCK = threading.Lock()
_SNAPSHOT: dict = {"rows": [], "as_of": 0}
SNAPSHOT_TTL_MS = 1000


def _snapshot_rows() -> tuple[list[dict], int]:
    now = _now_ms()
    if _SNAPSHOT["as_of"] and now - _SNAPSHOT["as_of"] < SNAPSHOT_TTL_MS:
        return _SNAPSHOT["rows"], _SNAPSHOT["as_of"]
    with _SNAPSHOT_LOCK:
        now = _now_ms()
        if _SNAPSHOT["as_of"] and now - _SNAPSHOT["as_of"] < SNAPSHOT_TTL_MS:
            return _SNAPSHOT["rows"], _SNAPSHOT["as_of"]
        rows = _collect_rows()
        as_of = _now_ms()
        _SNAPSHOT["rows"] = rows
        _SNAPSHOT["as_of"] = as_of
        return rows, as_of


def _apply_filters(
    rows: list[dict],
    status: str | None,
    since: str | None,
    branch: str | None,
) -> list[dict]:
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

@app.get("/healthz")
def healthz():
    """Cheap liveness probe. Does not touch ``~/.claude`` or require a token."""
    return {"ok": True}


@app.get("/api/sessions", dependencies=[Depends(require_token)])
def list_sessions(
    status: str | None = Query(None, description="Comma-separated status filter"),
    since: str | None = Query(None, description="ISO8601; only rows updated at/after"),
    branch: str | None = Query(None, description="Substring match on worktree branch"),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=10_000),
    offset: int = Query(0, ge=0),
):
    rows, as_of = _snapshot_rows()
    filtered = _apply_filters(rows, status, since, branch)
    total = len(filtered)
    page = filtered[offset : offset + limit]
    return {
        "sessions": page,
        "counts": _counts(filtered),
        "total": total,
        "limit": limit,
        "offset": offset,
        "as_of": as_of,
    }


@app.get("/api/sessions/{job_id}/postmortem", dependencies=[Depends(require_token)])
def postmortem(job_id: str):
    if not is_valid_job_id(job_id):
        raise HTTPException(400, "Invalid job id")
    target = None
    for st in iter_jobs():
        if st["_job_id"] == job_id:
            target = st
            break
    if not target:
        # Session was purged from ~/.claude/jobs/ — fall back to the archive
        # snapshot taken when it became terminal.
        archived = archive.fetch_archived_postmortem(job_id)
        if archived is None:
            raise HTTPException(404, "Session not found")
        return archived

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

    row = _session_row(target, live_worker_keys())
    row["archived"] = False
    return {
        "row": row,
        "timeline": timeline,
        "telemetry": telemetry,
    }


@app.get("/api/sessions/{job_id}/diff", dependencies=[Depends(require_token)])
def session_diff(job_id: str):
    """Return the cumulative ``git diff`` for a session vs the HEAD captured
    on first sight. Archived sessions serve a frozen snapshot."""
    if not is_valid_job_id(job_id):
        raise HTTPException(400, "Invalid job id")
    cwd: str | None = None
    for st in iter_jobs():
        if st["_job_id"] == job_id:
            cwd = st.get("cwd")
            break
    result = archive.diff_for_session(job_id, cwd)
    if cwd is None and not result.get("archived"):
        raise HTTPException(404, "Session not found")
    return result


@app.post("/api/sessions/{job_id}/stop", dependencies=[Depends(require_token)])
def stop_session(job_id: str):
    if not is_valid_job_id(job_id):
        raise HTTPException(400, "Invalid job id")
    if not request_stop(job_id):
        raise HTTPException(404, "Session not found")
    return {"ok": True, "job_id": job_id}


@app.get("/api/summary", dependencies=[Depends(require_token)])
def summary(
    status: str | None = Query(None, description="Comma-separated status filter"),
    since: str | None = Query(None, description="ISO8601; only rows updated at/after"),
    branch: str | None = Query(None, description="Substring match on worktree branch"),
):
    rows, as_of = _snapshot_rows()
    rows = _apply_filters(rows, status, since, branch)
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
        "as_of": as_of,
    }


HEARTBEAT_MS = 15_000


@app.get("/api/sessions/stream", dependencies=[Depends(require_token)])
async def sessions_stream(
    request: Request,
    interval: float = 2.5,
    status: str | None = Query(None),
    since: str | None = Query(None),
    branch: str | None = Query(None),
):
    """SSE stream: same shape as ``/api/sessions``, honours the same filters,
    and emits a comment heartbeat at least every 15s so proxies don't kill the
    connection. All subscribers share a single ``_snapshot_rows`` walk."""

    async def gen():
        last_payload = None
        last_emit = _now_ms()
        while True:
            if await request.is_disconnected():
                return
            rows, as_of = _snapshot_rows()
            filtered = _apply_filters(rows, status, since, branch)
            payload = {
                "sessions": filtered,
                "counts": _counts(filtered),
                "total": len(filtered),
                "as_of": as_of,
            }
            blob = json.dumps(payload, default=str)
            now = _now_ms()
            if blob != last_payload:
                last_payload = blob
                last_emit = now
                yield f"data: {blob}\n\n"
            elif now - last_emit >= HEARTBEAT_MS:
                last_emit = now
                yield ": ping\n\n"
            await asyncio.sleep(max(0.25, float(interval)))

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_token)])
def index():
    return HTMLResponse(_INDEX_HTML if _INDEX_HTML is not None else _load_index_html())


@app.exception_handler(HTTPException)
async def http_exc_handler(_request: Request, exc: HTTPException):
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
