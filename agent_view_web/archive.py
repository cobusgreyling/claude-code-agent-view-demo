"""SQLite archive of terminal sessions + per-session git base ref for diffs.

Why this exists
---------------
``~/.claude/jobs/<id>/`` is cleaned up by the supervisor when a session is
purged. Before this module the dashboard forgot the run the moment that
happened — completed cost, timeline, and tool history all gone. We snapshot
each session the first time we observe it in a terminal status and store a
JSON record (row + timeline + telemetry + diff) in SQLite, keyed by job_id.
Subsequent observations only re-archive when ``updated_at`` advances, so the
write rate stays bounded.

We also capture ``git rev-parse HEAD`` of the session's cwd the first time
the session is seen. That gives a stable base for ``git diff`` even after
the session writes its own commits, and lets the diff endpoint return the
cumulative change set vs the moment the agent started.

Persistence is silently skipped when ``AGENT_VIEW_DB=off`` or when the DB
cannot be opened (read-only mount, missing dir). The live dashboard keeps
working in that case — archive is a sidecar, not a hard dependency.
"""

import json
import logging
import os
import sqlite3
import subprocess
import threading
import time
from collections.abc import Iterable
from pathlib import Path

from . import state as state_mod
from .state import find_transcript
from .telemetry import analyze_transcript

log = logging.getLogger("agent_view_web")

TERMINAL_STATUSES = {"completed", "stopped", "failed"}

_DIFF_LIMIT_BYTES = 1_000_000  # 1 MB; cumulative diffs across long agent runs grow
_GIT_TIMEOUT_S = 4.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    job_id          TEXT PRIMARY KEY,
    session_id      TEXT,
    name            TEXT,
    intent          TEXT,
    detail          TEXT,
    status          TEXT,
    branch          TEXT,
    cli_version     TEXT,
    cwd             TEXT,
    created_at      TEXT,
    updated_at      TEXT,
    archived_at     TEXT,
    row_json        TEXT NOT NULL,
    timeline_json   TEXT NOT NULL,
    telemetry_json  TEXT NOT NULL,
    base_ref        TEXT,
    diff_text       TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions (updated_at);
CREATE INDEX IF NOT EXISTS idx_sessions_branch  ON sessions (branch);
CREATE INDEX IF NOT EXISTS idx_sessions_status  ON sessions (status);

CREATE TABLE IF NOT EXISTS base_refs (
    job_id       TEXT PRIMARY KEY,
    cwd          TEXT,
    base_ref     TEXT,
    captured_at  TEXT
);
"""

_LOCK = threading.Lock()


def _db_path() -> Path | None:
    override = os.environ.get("AGENT_VIEW_DB", "").strip()
    if override.lower() == "off":
        return None
    if override:
        return Path(override).expanduser()
    return state_mod._claude_home() / "agent-view-web.db"


def _connect() -> sqlite3.Connection | None:
    path = _db_path()
    if path is None:
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # ``isolation_level=None`` puts the connection in autocommit; we issue
        # statements one-by-one and there are no multi-statement transactions
        # to manage. ``check_same_thread=False`` lets the FastAPI threadpool
        # share a connection across worker threads — the per-call serialisation
        # is provided by ``_LOCK``.
        conn = sqlite3.connect(
            str(path), timeout=5.0, isolation_level=None, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA)
        return conn
    except (sqlite3.Error, OSError) as exc:
        log.warning("agent-view-web db at %s unavailable: %s", path, exc)
        return None


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------------------
# Git helpers — best-effort, fail closed.
# ---------------------------------------------------------------------------

def _run_git(args: list[str], cwd: str) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "--no-pager", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"},
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        log.debug("git %s in %s failed: %s", args, cwd, exc)
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _capture_head(cwd: str | None) -> str | None:
    if not cwd or not os.path.isdir(cwd):
        return None
    out = _run_git(["rev-parse", "HEAD"], cwd)
    return out.strip() if out else None


def _compute_diff(cwd: str | None, base_ref: str | None) -> str:
    if not cwd or not base_ref or not os.path.isdir(cwd):
        return ""
    out = _run_git(["diff", base_ref], cwd)
    if out is None:
        return ""
    if len(out) > _DIFF_LIMIT_BYTES:
        out = out[:_DIFF_LIMIT_BYTES] + "\n... [diff truncated]\n"
    return out


# ---------------------------------------------------------------------------
# Observation: hook called for every row in every snapshot.
# ---------------------------------------------------------------------------

def observe_row(state: dict, row: dict) -> None:
    """Capture base ref on first sight; archive on terminal status.

    Cheap on the hot path: one indexed lookup per row, then early return
    when there's no work to do. All failure modes log at warning and
    return — the live UI must not break because the archive cannot write.
    """
    job_id = row.get("id")
    if not job_id:
        return
    conn = _connect()
    if conn is None:
        return
    try:
        with _LOCK:
            _maybe_capture_base_ref(conn, job_id, row.get("cwd"))
            if row.get("status") in TERMINAL_STATUSES:
                _maybe_archive_session(conn, state, row)
    except sqlite3.Error as exc:
        log.warning("archive write failed for %s: %s", job_id, exc)
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _maybe_capture_base_ref(conn: sqlite3.Connection, job_id: str, cwd: str | None) -> None:
    """Record HEAD once per job. A row with empty ``base_ref`` means
    ``capture was attempted and failed`` so we don't keep re-invoking git."""
    existing = conn.execute(
        "SELECT 1 FROM base_refs WHERE job_id = ?", (job_id,)
    ).fetchone()
    if existing is not None:
        return
    base = _capture_head(cwd) or ""
    conn.execute(
        "INSERT OR REPLACE INTO base_refs(job_id, cwd, base_ref, captured_at)"
        " VALUES (?,?,?,?)",
        (job_id, cwd, base, _now_iso()),
    )


def _maybe_archive_session(conn: sqlite3.Connection, state: dict, row: dict) -> None:
    job_id = row["id"]
    prior = conn.execute(
        "SELECT updated_at FROM sessions WHERE job_id = ?", (job_id,)
    ).fetchone()
    if prior and (prior["updated_at"] or "") >= (row.get("updated_at") or ""):
        return

    timeline = _read_timeline(state.get("_timeline_path", ""))
    telemetry: dict = {}
    sid = state.get("sessionId") or row.get("session_id")
    if sid:
        tpath = find_transcript(sid)
        if tpath:
            telemetry = analyze_transcript(tpath)

    base_row = conn.execute(
        "SELECT base_ref FROM base_refs WHERE job_id = ?", (job_id,)
    ).fetchone()
    base_ref = (base_row["base_ref"] or "") if base_row else ""
    diff_text = _compute_diff(row.get("cwd"), base_ref) if base_ref else ""

    conn.execute(
        """
        INSERT OR REPLACE INTO sessions (
            job_id, session_id, name, intent, detail, status, branch,
            cli_version, cwd, created_at, updated_at, archived_at,
            row_json, timeline_json, telemetry_json, base_ref, diff_text
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            job_id,
            row.get("session_id"),
            row.get("name"),
            row.get("intent"),
            row.get("detail"),
            row.get("status"),
            row.get("branch"),
            row.get("cli_version"),
            row.get("cwd"),
            row.get("created_at"),
            row.get("updated_at"),
            _now_iso(),
            json.dumps(row, default=str),
            json.dumps(timeline),
            json.dumps(telemetry, default=str),
            base_ref or None,
            diff_text,
        ),
    )


def _read_timeline(timeline_path: str) -> list[dict]:
    if not timeline_path:
        return []
    p = Path(timeline_path)
    if not p.exists():
        return []
    out: list[dict] = []
    try:
        text = p.read_text()
    except OSError:
        return []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


# ---------------------------------------------------------------------------
# Read paths used by the API layer.
# ---------------------------------------------------------------------------

def diff_for_session(job_id: str, cwd: str | None) -> dict:
    """Return ``{base_ref, diff, archived}`` for ``job_id``.

    Archived sessions: serve the diff snapshotted at terminal time.
    Live sessions: capture base ref on first sight and ``git diff`` against
    it now. Returns empty strings when the cwd isn't a git repo.
    """
    conn = _connect()
    if conn is None:
        return {"base_ref": None, "diff": "", "archived": False}
    try:
        archived = conn.execute(
            "SELECT base_ref, diff_text FROM sessions WHERE job_id = ?", (job_id,)
        ).fetchone()
        if archived:
            return {
                "base_ref": archived["base_ref"],
                "diff": archived["diff_text"] or "",
                "archived": True,
            }
        with _LOCK:
            _maybe_capture_base_ref(conn, job_id, cwd)
        row = conn.execute(
            "SELECT base_ref FROM base_refs WHERE job_id = ?", (job_id,)
        ).fetchone()
        base_ref = (row["base_ref"] or "") if row else ""
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass
    return {
        "base_ref": base_ref or None,
        "diff": _compute_diff(cwd, base_ref) if base_ref else "",
        "archived": False,
    }


def iter_archived_rows(live_ids: set[str]) -> Iterable[dict]:
    """Yield row dicts for archived sessions whose job_id is not in ``live_ids``.

    Each row is the ``_session_row`` payload that was stored at archive time,
    with ``archived=True`` tagged on so the UI can mark it.
    """
    conn = _connect()
    if conn is None:
        return
    try:
        cur = conn.execute(
            "SELECT job_id, row_json FROM sessions ORDER BY updated_at DESC"
        )
        for r in cur:
            if r["job_id"] in live_ids:
                continue
            try:
                row = json.loads(r["row_json"])
            except json.JSONDecodeError:
                continue
            row["archived"] = True
            yield row
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def fetch_archived_postmortem(job_id: str) -> dict | None:
    """Return the full archive payload for a purged session, or None."""
    conn = _connect()
    if conn is None:
        return None
    try:
        r = conn.execute(
            "SELECT row_json, timeline_json, telemetry_json, base_ref, diff_text"
            " FROM sessions WHERE job_id = ?",
            (job_id,),
        ).fetchone()
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass
    if not r:
        return None
    try:
        row = json.loads(r["row_json"])
    except json.JSONDecodeError:
        row = {"id": job_id}
    try:
        timeline = json.loads(r["timeline_json"])
    except json.JSONDecodeError:
        timeline = []
    try:
        telemetry = json.loads(r["telemetry_json"])
    except json.JSONDecodeError:
        telemetry = {}
    row["archived"] = True
    return {
        "row": row,
        "timeline": timeline,
        "telemetry": telemetry,
        "diff": {
            "base_ref": r["base_ref"],
            "diff": r["diff_text"] or "",
            "archived": True,
        },
    }
