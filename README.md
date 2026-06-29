# Agent View Web

![Agent View Web — dashboard with post-mortem drawer](images/hero.jpg)

Web companion for Claude Code's `claude agents` Agent View — same rows, one extra column the TUI doesn't show, and a per-session **post-mortem drawer**.

Agent View tells you *what is running*. This tells you *what each session has cost, how many tools it has burned, and exactly what it did*.

## What it does

- **Live table** of every background session in `~/.claude/jobs/` — status, name, intent, idle time, branch.
- **Telemetry columns** — tool calls, input/output tokens, cost, model. The column Agent View should have.
- **Post-mortem drawer** — click any row. Get the full state timeline, every tool call with arguments, every file touched, total duration, a cost breakdown, and the cumulative `git diff` since the session started.
- **Persistent archive** — completed sessions are snapshotted into SQLite the moment they reach a terminal status, so the dashboard still has them after `~/.claude/jobs/<id>/` is purged. Archived rows show up in the live table tagged with an `archived` pill.
- **Stop a session** from the drawer — drops a `STOP` sentinel the supervisor picks up.
- **Per-message cost** — sessions that mix models (Haiku for compaction, Sonnet/Opus for the loop) get billed correctly per message.
- **Search / filter / rollup** — `/api/sessions?status=…&branch=…&since=…&limit=&offset=` and `/api/summary` (with the same filters) for cost-by-day, by-branch, by-model.
- **Live updates over SSE** — the dashboard subscribes to `/api/sessions/stream`; the stream honours the same filters and ships a heartbeat so proxies don't kill it. Polling is the fallback.
- **LAN-reachable with auth** — `--bind` exposes it on 0.0.0.0 and requires a token; triage from your phone without leaking transcripts.

No daemon. One small SQLite file alongside `~/.claude/` to hold the archive — opt out with `AGENT_VIEW_DB=off`. Otherwise reads the same on-disk state the supervisor writes; nothing is captured separately while the session is live.

## Install

```bash
pipx install git+https://github.com/cobusgreyling/claude-code-agent-view-demo.git
# or
git clone https://github.com/cobusgreyling/claude-code-agent-view-demo.git
cd claude-code-agent-view-demo
pip install -e .
```

Requires Python 3.10+ and a recent Claude Code (`v2.1.139` or later, where Agent View shipped).

## Run

```bash
agent-view-web
# → open http://127.0.0.1:7777
```

LAN mode — exposes the dashboard on `0.0.0.0` and **requires a token**. If you don't pass one, a single-session token is generated and printed:

```bash
agent-view-web --bind
# → AGENT_VIEW_TOKEN=… (generated)
# → open http://<host>:7777/?token=…
```

Bring your own token (also picked up from `AGENT_VIEW_TOKEN`):

```bash
agent-view-web --bind --token "$(openssl rand -hex 16)"
```

Custom port and a longer stale window:

```bash
agent-view-web --port 8088 --stale-after 600000  # 10 minutes
```

### Docker

```bash
docker build -t agent-view-web .
docker run --rm -p 7777:7777 -v "$HOME/.claude:/claude-home:ro" \
  -e AGENT_VIEW_TOKEN=please-change-me agent-view-web
```

## How it reads state

| File | Used for |
|---|---|
| `~/.claude/jobs/<short-id>/state.json` | Current status, intent, branch, session id |
| `~/.claude/jobs/<short-id>/timeline.jsonl` | State transition history (drawer timeline) |
| `~/.claude/projects/.../<session-id>.jsonl` | Tool calls, token usage, files touched, model |

Status buckets: **Ready / Input / Working / Completed / Stopped / Failed**.

`Stopped` is the bucket that isn't in the TUI: a session whose `state.json` still says `working` but the supervisor's `daemon.status.json` has no live worker for it (typical after sleep, daemon restart, or an abandoned session). The dashboard cross-checks the two and demotes stale "working" rows to "stopped" so the count is honest. Tune the threshold with `--stale-after <ms>` or `AGENT_VIEW_STALE_MS`.

## Persistence

By default the dashboard writes a small SQLite file at `${AGENT_VIEW_CLAUDE_HOME:-~/.claude}/agent-view-web.db`. Override the path with `AGENT_VIEW_DB=/path/to/file.db`, or disable persistence entirely with `AGENT_VIEW_DB=off`.

Two things land in the DB:

| Table | Written when | What's stored |
|---|---|---|
| `sessions`  | Session first observed in a terminal status (`completed` / `stopped` / `failed`), and re-written whenever its `updated_at` advances | The same row payload the live table shows, plus the timeline jsonl, telemetry snapshot, and the cumulative diff vs the captured base ref. Survives `~/.claude/jobs/<id>/` cleanup. |
| `base_refs` | First time the dashboard sees a session — captures `git rev-parse HEAD` of the session's `cwd` | One row per session. Empty `base_ref` means capture was attempted and the cwd wasn't a git repo, so we don't re-invoke git on every refresh. |

Archived rows show up in `/api/sessions` once the live job directory disappears, marked with `"archived": true`. `/api/sessions/{id}/postmortem` falls back to the archive when the live state is gone.

## Diff in the drawer

Every drawer fetches `/api/sessions/{id}/diff`:

- **Live session** → `git diff <base_ref>` run inside the session's `cwd`, where `<base_ref>` is the HEAD captured the first time we saw the session. This is the cumulative change set since the agent started, including uncommitted edits.
- **Archived session** → the diff text snapshotted at terminal time, frozen so it's stable after the working tree moves on.

Diffs over 1 MB are truncated. If the cwd isn't a git repo, the diff section reports that and the rest of the drawer still renders.

## API

| Endpoint | Method | Notes |
|---|---|---|
| `/api/sessions` | GET | `?status=working,input`, `?branch=…`, `?since=2026-05-21T08:00:00Z`, `?limit=N&offset=M` (defaults: limit=500, offset=0). Response includes `total` and `as_of`. |
| `/api/sessions/stream` | GET | Server-sent events; same payload and filters as `/api/sessions`. Sends `: ping` heartbeats at least every 15 s. |
| `/api/sessions/{id}/postmortem` | GET | Timeline + full telemetry. Falls back to the archive for purged sessions. `{id}` must match `^[A-Za-z0-9][A-Za-z0-9_-]*$`. |
| `/api/sessions/{id}/diff` | GET | `{base_ref, diff, archived}` — `git diff` since the session was first observed. Frozen snapshot for archived sessions. |
| `/api/sessions/{id}/stop` | POST | Atomically writes a `STOP` sentinel in the job dir. Same `{id}` shape rule as above. |
| `/api/summary` | GET | Total cost, plus rollups by day / branch / model / cwd. Accepts the same `status` / `branch` / `since` filters as `/api/sessions`. |
| `/healthz` | GET | Liveness probe — open, no token required. |

If `AGENT_VIEW_TOKEN` is set, every endpoint except `/healthz` requires `Authorization: Bearer <token>` or `?token=<token>`.

Snapshots of the on-disk state are reused across concurrent requests for one second, so an extra SSE subscriber does not multiply the filesystem walk.

## Demo mode

Point the dashboard at a different `~/.claude` directory with the `AGENT_VIEW_CLAUDE_HOME` env var:

```bash
AGENT_VIEW_CLAUDE_HOME="$(pwd)/samples/.claude" python -m agent_view_web
```

The repo ships a `samples/` tree with five fake sessions across every status bucket — useful for screenshots, demos, or development without leaking real session data.

## Notes on cost

`agent_view_web/pricing.py` ships approximate Anthropic API rates per million tokens. To keep billing accurate without forking, point `AGENT_VIEW_PRICING` at a JSON file shaped like:

```json
{
  "claude-opus-4-7":   [15.0, 75.0, 18.75, 1.50],
  "claude-sonnet-4-6": [3.0,  15.0, 3.75,  0.30],
  "claude-haiku-4-5":  [0.80, 4.0,  1.00,  0.08]
}
```

Tuple order is `(input, output, cache_write, cache_read)`. Entries replace the matching defaults; anything not listed keeps its built-in rate. Cost is computed **per assistant message** using each message's own `model`, so sessions that switch between Opus/Sonnet/Haiku mid-run are billed correctly. A one-time warning is logged the first time an unknown model is seen (it then bills at a fallback rate).

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check agent_view_web tests
```

CI runs the same on every push (see `.github/workflows/ci.yml`). The `samples/.claude` fixture is what the tests run against.

## Layout

```
agent_view_web/
├── app.py            # FastAPI app + routes
├── state.py          # Discovers jobs in ~/.claude
├── telemetry.py      # Parses transcript jsonl
├── archive.py        # SQLite snapshot of terminal sessions + git diff capture
├── pricing.py        # Model → cost rates
├── __main__.py       # CLI entrypoint
└── static/
    └── index.html    # Single-file dashboard (vanilla JS, no build step)
```

## What it is not

- Not a clone of `claude agents` — run that for the TUI.
- Not cross-machine — yet. The state files are local; aggregating across hosts is a v2.
- Not a transcript capture tool. The archive keeps the row, timeline, telemetry snapshot, and diff for purged sessions, but does not mirror the underlying transcript jsonl — if that file is deleted from `~/.claude/projects/`, the tool-call list and token totals in the archived snapshot are all you have.

## License

MIT.
