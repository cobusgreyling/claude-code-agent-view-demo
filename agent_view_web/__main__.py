"""CLI entrypoint: python -m agent_view_web"""

import argparse
import os
import secrets
import sys

import uvicorn

from . import __version__


def _is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost")


def main() -> None:
    parser = argparse.ArgumentParser(prog="agent_view_web")
    parser.add_argument("--version", action="version", version=f"agent-view-web {__version__}")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Interface to bind. Default 127.0.0.1.")
    parser.add_argument("--port", type=int, default=7777)
    parser.add_argument(
        "--bind",
        action="store_true",
        help="Shortcut for --host 0.0.0.0 (reach the dashboard on the LAN). "
             "Requires --token (or AGENT_VIEW_TOKEN).",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Require this token on every request. Auto-generated if --bind "
             "is set and no token is provided. Also picked up from "
             "AGENT_VIEW_TOKEN.",
    )
    parser.add_argument(
        "--stale-after",
        type=int,
        default=None,
        help="Milliseconds after which a 'working' session with no live "
             "worker is demoted to 'stopped'. Default 300000 (5min).",
    )
    args = parser.parse_args()

    host = "0.0.0.0" if args.bind else args.host
    public = not _is_loopback(host)

    token = args.token or os.environ.get("AGENT_VIEW_TOKEN") or ""
    if public and not token:
        token = secrets.token_urlsafe(24)
        print(
            f"[agent-view-web] no --token provided for public bind ({host}); "
            f"generated one for this session:\n  AGENT_VIEW_TOKEN={token}",
            file=sys.stderr,
        )
    if token:
        os.environ["AGENT_VIEW_TOKEN"] = token
        print(f"[agent-view-web] auth enabled — use ?token={token} or "
              f"Authorization: Bearer {token}", file=sys.stderr)

    if args.stale_after is not None:
        os.environ["AGENT_VIEW_STALE_MS"] = str(args.stale_after)

    uvicorn.run(
        "agent_view_web.app:app",
        host=host,
        port=args.port,
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    main()
