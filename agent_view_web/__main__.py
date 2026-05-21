"""CLI entrypoint: python -m agent_view_web"""

import argparse

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(prog="agent_view_web")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7777)
    parser.add_argument(
        "--bind",
        action="store_true",
        help="Bind to 0.0.0.0 so the dashboard is reachable on the LAN.",
    )
    args = parser.parse_args()
    host = "0.0.0.0" if args.bind else args.host
    uvicorn.run(
        "agent_view_web.app:app",
        host=host,
        port=args.port,
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    main()
