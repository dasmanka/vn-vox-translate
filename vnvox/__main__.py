"""CLI launcher entrypoint (`python -m vnvox`)."""

from __future__ import annotations

import argparse
import threading
import time
import webbrowser

import uvicorn

from vnvox.config import DEFAULT_SERVER_HOST, DEFAULT_SERVER_PORT
from vnvox.server import create_app


def _open_browser_delayed(url: str, delay: float = 1.0) -> None:
    def _worker() -> None:
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="vnvox",
        description="VN-Vox & Translate — Accessibility, Multi-Voice AI Dubbing & Context Translation Companion",
    )
    parser.add_argument("--host", default=DEFAULT_SERVER_HOST, help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_SERVER_PORT, help="Bind port (default: 17420)")
    parser.add_argument(
        "--open-browser",
        action="store_true",
        default=False,
        help="Automatically open the web dashboard in the default browser",
    )
    args = parser.parse_args(argv)

    server_url = f"http://{args.host}:{args.port}"
    application = create_app(server_url=server_url)

    if args.open_browser:
        _open_browser_delayed(server_url, delay=1.0)

    uvicorn.run(
        application,
        host=args.host,
        port=args.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
