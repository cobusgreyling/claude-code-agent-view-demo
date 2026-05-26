"""Persistence + diff endpoint tests.

Covers archive lifecycle (terminal sessions survive job-dir purge), base-ref
capture against a real git repo, diff endpoint payload, postmortem fallback,
and the ``AGENT_VIEW_DB=off`` disable switch.
"""

import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path


def _db_path(claude_home: Path) -> Path:
    return claude_home / "agent-view-web.db"


def _purge_job(claude_home: Path, job_id: str) -> None:
    shutil.rmtree(claude_home / "jobs" / job_id)


def _invalidate_snapshot():
    import agent_view_web.app as app_mod
    app_mod._SNAPSHOT["as_of"] = 0


def test_terminal_sessions_get_archived(client, claude_home):
    # First request: archive observer runs for every row in the snapshot. The
    # completed and failed samples should be written into SQLite.
    client.get("/api/sessions")
    conn = sqlite3.connect(str(_db_path(claude_home)))
    rows = {r[0] for r in conn.execute("SELECT job_id FROM sessions")}
    conn.close()
    assert {"d4e5f6a7", "e5f6a7b8"}.issubset(rows)


def test_working_session_not_archived(client, claude_home):
    client.get("/api/sessions")
    conn = sqlite3.connect(str(_db_path(claude_home)))
    rows = {r[0] for r in conn.execute("SELECT job_id FROM sessions")}
    conn.close()
    # a1b2c3d4 is 'working' in the sample, must not be archived.
    assert "a1b2c3d4" not in rows


def test_archived_row_appears_after_job_dir_purge(client, claude_home):
    client.get("/api/sessions")  # seed archive
    _purge_job(claude_home, "d4e5f6a7")
    _invalidate_snapshot()

    payload = client.get("/api/sessions").json()
    rows_by_id = {r["id"]: r for r in payload["sessions"]}
    assert "d4e5f6a7" in rows_by_id
    assert rows_by_id["d4e5f6a7"]["archived"] is True
    # And the live ones remain unmarked.
    assert rows_by_id["a1b2c3d4"]["archived"] is False


def test_postmortem_falls_back_to_archive(client, claude_home):
    client.get("/api/sessions")
    _purge_job(claude_home, "d4e5f6a7")
    _invalidate_snapshot()

    r = client.get("/api/sessions/d4e5f6a7/postmortem")
    assert r.status_code == 200
    data = r.json()
    assert data["row"]["id"] == "d4e5f6a7"
    assert data["row"]["archived"] is True
    assert isinstance(data["timeline"], list)
    assert "telemetry" in data
    # Archive payload includes the frozen diff snapshot (may be empty when
    # the sample cwd was not a git repo).
    assert "diff" in data


def test_postmortem_404_for_unknown_when_not_archived(client):
    assert client.get("/api/sessions/never-seen/postmortem").status_code == 404


def test_diff_endpoint_returns_base_ref_and_changes(client, claude_home, tmp_path):
    """Point a sample session at a real git repo and assert the diff endpoint
    reports the base ref it captured and the working-tree changes since."""
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def git(*args):
        subprocess.run(["git", *args], cwd=str(repo), check=True, env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    git("init", "-q", "-b", "main")
    (repo / "file.txt").write_text("hello\n")
    git("add", ".")
    git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "seed")

    # Point a sample row at the repo so observe_row captures HEAD here.
    sp = claude_home / "jobs" / "a1b2c3d4" / "state.json"
    state = json.loads(sp.read_text())
    state["cwd"] = str(repo)
    sp.write_text(json.dumps(state))

    # First scan: captures base ref.
    client.get("/api/sessions")

    # Now mutate the working tree — simulates the agent editing files.
    (repo / "file.txt").write_text("hello\nworld\n")

    _invalidate_snapshot()
    r = client.get("/api/sessions/a1b2c3d4/diff")
    assert r.status_code == 200
    data = r.json()
    assert data["base_ref"], "base ref should have been captured on first sight"
    assert len(data["base_ref"]) == 40  # full sha
    assert "+world" in data["diff"]
    assert data["archived"] is False


def test_diff_endpoint_empty_when_cwd_not_a_git_repo(client):
    client.get("/api/sessions")  # ensure base_ref capture attempted
    r = client.get("/api/sessions/c3d4e5f6/diff")
    assert r.status_code == 200
    data = r.json()
    # Sample cwd does not exist on the filesystem → no base ref, empty diff.
    assert data["base_ref"] in (None, "")
    assert data["diff"] == ""


def test_diff_endpoint_rejects_invalid_job_id(client):
    assert client.get("/api/sessions/abc..xyz/diff").status_code == 400


def test_diff_endpoint_404_for_unknown_unarchived_id(client):
    client.get("/api/sessions")
    assert client.get("/api/sessions/never-seen/diff").status_code == 404


def test_archive_disabled_with_env(client, claude_home, monkeypatch):
    monkeypatch.setenv("AGENT_VIEW_DB", "off")
    client.get("/api/sessions")
    # No DB file should be created.
    assert not _db_path(claude_home).exists()


def test_base_ref_capture_only_runs_once(client, claude_home, tmp_path):
    """The empty-base sentinel means we should not keep invoking git for a
    cwd that previously failed to capture (e.g. not a repo)."""
    client.get("/api/sessions")
    conn = sqlite3.connect(str(_db_path(claude_home)))
    first = list(conn.execute("SELECT job_id, captured_at FROM base_refs"))
    conn.close()

    _invalidate_snapshot()
    client.get("/api/sessions")
    conn = sqlite3.connect(str(_db_path(claude_home)))
    second = list(conn.execute("SELECT job_id, captured_at FROM base_refs"))
    conn.close()

    # Same set of rows, captured_at unchanged — meaning observe_row did not
    # re-INSERT for these job_ids on the second pass.
    assert sorted(first) == sorted(second)


def test_re_archive_advances_on_updated_at_change(client, claude_home):
    client.get("/api/sessions")
    sp = claude_home / "jobs" / "d4e5f6a7" / "state.json"
    state = json.loads(sp.read_text())
    state["updatedAt"] = "2099-01-01T00:00:00.000Z"
    state["detail"] = "post-update detail"
    sp.write_text(json.dumps(state))

    _invalidate_snapshot()
    client.get("/api/sessions")

    conn = sqlite3.connect(str(_db_path(claude_home)))
    row = conn.execute(
        "SELECT detail, updated_at FROM sessions WHERE job_id = ?",
        ("d4e5f6a7",),
    ).fetchone()
    conn.close()
    assert row[0] == "post-update detail"
    assert row[1] == "2099-01-01T00:00:00.000Z"
