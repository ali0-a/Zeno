from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .app import create_app
from .config import Settings


def main():
    parser = argparse.ArgumentParser(description="Run Zeno's private agent dashboard.")
    parser.add_argument("--env-file", type=Path, default=Path(".env.local"))
    parser.add_argument(
        "--backend", choices=["browser", "remote", "native", "mac_background", "windows_background"]
    )
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--container", action="store_true", help="Listen on the container network; publish to loopback only."
    )
    parser.add_argument("--allow-native", action="store_true", help="Enable personal desktop control.")
    args = parser.parse_args()
    settings = Settings.load(args.env_file)
    if args.backend:
        settings.backend = args.backend
    if settings.backend in {"native", "mac_background", "windows_background"} and not args.allow_native:
        parser.error("Native desktop control requires the explicit --allow-native flag.")
    if args.allow_native and args.container:
        parser.error("Personal desktop control requires a local, loopback-only dashboard.")
    settings.allow_native = args.allow_native
    print(f"\nZeno · {settings.model}")
    print(f"Private dashboard: http://127.0.0.1:{args.port}/#token={settings.access_token}")
    print("Keep this session link private. Ctrl+C shuts down the agent.\n", flush=True)
    uvicorn.run(
        create_app(settings),
        host="0.0.0.0" if args.container else "127.0.0.1",
        port=args.port,
        access_log=False,
    )


if __name__ == "__main__":
    main()
