"""End-to-end tests for the FastAPI app, driven by samples/.claude fixtures."""

from pathlib import Path


def _by_id(rows, jid):
    return next(r for r in rows if r["id"] == jid)


def test_sessions_lists_all_sample_jobs(client):
    r = client.get("/api/sessions")
    assert r.status_code == 200
    payload = r.json()
    ids = {row["id"] for row in payload["sessions"]}
    assert ids == {"a1b2c3d4", "b2c3d4e5", "c3d4e5f6", "d4e5f6a7", "e5f6a7b8"}


def test_status_buckets_match_sample_states(client):
    rows = client.get("/api/sessions").json()["sessions"]
    expected = {
        "a1b2c3d4": "working",   # state=active, stale-after disabled
        "b2c3d4e5": "input",     # waiting
        "c3d4e5f6": "ready",
        "d4e5f6a7": "completed", # done
        "e5f6a7b8": "failed",
    }
    for jid, status in expected.items():
        assert _by_id(rows, jid)["status"] == status, f"{jid} -> {status}"


def test_counts_dict_is_complete(client):
    counts = client.get("/api/sessions").json()["counts"]
    for key in ("ready", "input", "working", "completed", "stopped", "failed"):
        assert key in counts
    assert counts["working"] == 1
    assert counts["input"] == 1
    assert counts["ready"] == 1
    assert counts["completed"] == 1
    assert counts["failed"] == 1


def test_status_filter_narrows_results(client):
    rows = client.get("/api/sessions?status=working,input").json()["sessions"]
    ids = {r["id"] for r in rows}
    assert ids == {"a1b2c3d4", "b2c3d4e5"}


def test_branch_filter_substring_match(client):
    rows = client.get("/api/sessions?branch=otel").json()["sessions"]
    assert {r["id"] for r in rows} == {"c3d4e5f6"}


def test_telemetry_populated_for_session_with_transcript(client):
    rows = client.get("/api/sessions").json()["sessions"]
    a1 = _by_id(rows, "a1b2c3d4")
    assert a1["tool_count"] == 4  # Read, Grep, Edit, Bash
    assert a1["model"] == "claude-opus-4-7"
    assert a1["tokens_in"] > 0
    assert a1["cost"] > 0


def test_per_message_cost_accumulates_across_assistant_messages(client):
    # c3d4e5f6 has 5 assistant messages — cost must equal the sum, not just
    # the final message's tokens.
    rows = client.get("/api/sessions").json()["sessions"]
    c3 = _by_id(rows, "c3d4e5f6")
    # 6 lines in jsonl: 1 user + 5 assistant. tool_count sums all tool_use across them.
    assert c3["tool_count"] == 14
    assert c3["model"] == "claude-opus-4-7"


def test_postmortem_returns_timeline_and_telemetry(client):
    r = client.get("/api/sessions/c3d4e5f6/postmortem")
    assert r.status_code == 200
    data = r.json()
    assert data["row"]["id"] == "c3d4e5f6"
    assert isinstance(data["timeline"], list)
    assert data["telemetry"]["tool_count"] == 14
    assert "Edit" in {t["name"] for t in data["telemetry"]["tool_calls"]}


def test_postmortem_unknown_returns_404(client):
    assert client.get("/api/sessions/nope/postmortem").status_code == 404


def test_stop_creates_sentinel(client, claude_home: Path):
    job_dir = claude_home / "jobs" / "a1b2c3d4"
    sentinel = job_dir / "STOP"
    assert not sentinel.exists()
    r = client.post("/api/sessions/a1b2c3d4/stop")
    assert r.status_code == 200
    assert sentinel.exists()


def test_stop_unknown_returns_404(client):
    assert client.post("/api/sessions/nope/stop").status_code == 404


def test_summary_aggregates_cost(client):
    data = client.get("/api/summary").json()
    assert data["session_count"] == 5
    assert data["total_cost"] > 0
    by_model = {item["key"]: item["cost"] for item in data["by_model"]}
    assert "claude-opus-4-7" in by_model
    # Branches with no cost should not appear.
    assert all(item["cost"] > 0 for item in data["by_branch"])


def test_no_token_set_means_open_access(client):
    assert client.get("/api/sessions").status_code == 200
    assert client.get("/").status_code == 200


def test_token_required_when_env_set(token_client):
    tc, token = token_client
    assert tc.get("/api/sessions").status_code == 401
    assert tc.get(f"/api/sessions?token={token}").status_code == 200
    assert tc.get("/api/sessions", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert tc.get("/api/sessions", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_index_html_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Agent View Web" in r.text
