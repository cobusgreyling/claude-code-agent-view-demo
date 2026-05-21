# Agent View Web

![Agent View Web — dashboard with post-mortem drawer](images/hero.jpg)

Web companion for Claude Code's `claude agents` Agent View — same rows, one extra column the TUI doesn't show, and a per-session **post-mortem drawer**.

Agent View tells you *what is running*. This tells you *what each session has cost, how many tools it has burned, and exactly what it did*.

## What it does

- **Live table** of every background session in `~/.claude/jobs/` — status, name, intent, idle time, branch.
- **Telemetry columns** — tool calls, input/output tokens, cost, model. The column Agent View should have.
- **Post-mortem drawer** — click any row. Get the full state timeline, every tool call with arguments, every file touched, total duration, and a cost breakdown.
- **LAN-reachable** — run with `--bind` and triage from your phone.

No daemon. No DB. Reads the same on-disk state the supervisor writes; nothing is captured separately.

## Install

```bash
git clone https://github.com/cobusgreyling/claude-code-agent-view-demo.git
cd claude-code-agent-view-demo
pip install -r requirements.txt
```

Requires Python 3.10+ and a recent Claude Code (`v2.1.139` or later, where Agent View shipped).

## Run

```bash
python -m agent_view_web
# → open http://127.0.0.1:7777
```

LAN mode (reach it from another machine or your phone on the same network):

```bash
python -m agent_view_web --bind
# → bound on 0.0.0.0:7777
```

Custom port:

```bash
python -m agent_view_web --port 8088
```

## How it reads state

| File | Used for |
|---|---|
| `~/.claude/jobs/<short-id>/state.json` | Current status, intent, branch, session id |
| `~/.claude/jobs/<short-id>/timeline.jsonl` | State transition history (drawer timeline) |
| `~/.claude/projects/.../<session-id>.jsonl` | Tool calls, token usage, files touched, model |

Status buckets: **Ready / Input / Working / Completed / Stopped / Failed**.

`Stopped` is the bucket that isn't in the TUI: a session whose `state.json` still says `working` but the supervisor's `daemon.status.json` has no live worker for it (typical after sleep, daemon restart, or an abandoned session). The dashboard cross-checks the two and demotes stale "working" rows to "stopped" so the count is honest.

## Demo mode

Point the dashboard at a different `~/.claude` directory with the `AGENT_VIEW_CLAUDE_HOME` env var:

```bash
AGENT_VIEW_CLAUDE_HOME="$(pwd)/samples/.claude" python -m agent_view_web
```

The repo ships a `samples/` tree with five fake sessions across every status bucket — useful for screenshots, demos, or development without leaking real session data.

## Notes on cost

`agent_view_web/pricing.py` holds approximate Anthropic API rates per million tokens. Override the dict for your exact pricing — the calc is per-message, so cache reads and cache writes are billed separately.

## Layout

```
agent_view_web/
├── app.py            # FastAPI app + routes
├── state.py          # Discovers jobs in ~/.claude
├── telemetry.py      # Parses transcript jsonl
├── pricing.py        # Model → cost rates
├── __main__.py       # CLI entrypoint
└── static/
    └── index.html    # Single-file dashboard (vanilla JS, no build step)
```

## What it is not

- Not a clone of `claude agents` — run that for the TUI.
- Not cross-machine — yet. The state files are local; aggregating across hosts is a v2.
- Not a session capture tool. If a session is purged from `~/.claude/jobs/`, it's gone.

## License

MIT.
