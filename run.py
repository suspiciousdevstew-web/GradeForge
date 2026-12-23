# GradeForge - AI paper marking workbench.
# Copyright (C) 2026 Kairui Su (苏恺瑞)
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0

from __future__ import annotations

import argparse
import os
import socket
import threading
import webbrowser

from gradeforge import __version__
from gradeforge.api_config import masked_api_config
from gradeforge.auth import get_or_create_server_token, is_loopback_address
from gradeforge.config import ensure_data_files, load_local_env


def main() -> None:
    parser = argparse.ArgumentParser(description="Run GradeForge.")
    parser.add_argument("--web", action="store_true", help="Start the FastAPI web UI (default).")
    parser.add_argument(
        "--preview",
        "--app-preview",
        action="store_true",
        help="Open the same HTML UI used inside the packaged macOS app.",
    )
    parser.add_argument("--desktop", action="store_true", help=argparse.SUPPRESS)  # retired Tk UI, see docs/LEGACY_HISTORY.md
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser automatically.")
    parser.add_argument("--host", default=None, help="Host for the web UI. Defaults to GRADEFORGE_HOST or 127.0.0.1.")
    parser.add_argument("--port", type=int, default=None, help="Port for the web UI. Defaults to GRADEFORGE_PORT or 3000.")
    parser.add_argument("--require-auth", action="store_true", help="Enforce HTTP token authentication even on localhost.")
    parser.add_argument("--status", action="store_true", help="Print the active marking AI / API configuration, then exit.")
    args = parser.parse_args()

    load_local_env()
    ensure_data_files()

    if args.status:
        cfg = masked_api_config()
        print(f"Marking AI provider: {cfg['provider']}")
        print(f"Marking AI model: {cfg['model']} (effort={cfg['reasoningEffort']}, wire={cfg['wireApi']})")
        print(f"Base URL: {cfg['baseUrl']}")
        print(f"Secret storage: {cfg.get('secretBackend', 'macos-keychain')}")
        print(f"API key configured: {cfg['apiKeySet']} ({cfg['apiKeyMasked'] or 'unset'}) via {cfg['source']}")
        return

    if args.desktop:
        raise SystemExit(
            "The legacy Tkinter desktop UI was retired in v5.0.0 (see docs/LEGACY_HISTORY.md). "
            "Run without --desktop to use the web UI."
        )

    import uvicorn

    host = args.host or os.environ.get("GRADEFORGE_HOST", "127.0.0.1")
    os.environ["GRADEFORGE_BIND_HOST"] = host
    if args.require_auth:
        os.environ["GRADEFORGE_REQUIRE_AUTH"] = "1"

    try:
        preferred_port = _parse_port(args.port if args.port is not None else os.environ.get("GRADEFORGE_PORT", "3000"))
        port = _available_port(host, preferred_port)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    browser_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    url = f"http://{browser_host}:{port}"
    if port != preferred_port:
        print(f"Port {preferred_port} is already in use; using {port} instead.", flush=True)
    print(f"Starting GradeForge v{__version__} at {url}", flush=True)
    if not is_loopback_address(host) or os.environ.get("GRADEFORGE_REQUIRE_AUTH", "").strip().lower() in {"1", "true", "yes", "on"}:
        token = get_or_create_server_token()
        print(
            f"[Security] Non-local / authenticated bind enabled ({host}). "
            f"Access token (stored in macOS Keychain): {token}",
            flush=True,
        )
    print("Leave this terminal running while you use GradeForge.", flush=True)
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open_new_tab(url)).start()
    uvicorn.run("gradeforge.server:app", host=host, port=port, reload=False)


def _available_port(host: str, preferred_port: int) -> int:
    # Wildcard binds are probed on loopback; IPv6 hosts need an AF_INET6 socket or every probe "fails" as free.
    if not 1 <= preferred_port <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    probe_host = {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(host, host)
    family = socket.AF_INET6 if ":" in probe_host else socket.AF_INET
    last_port = min(preferred_port + 19, 65535)
    for port in range(preferred_port, last_port + 1):
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            if sock.connect_ex((probe_host, port)) != 0:
                return port
    raise OSError(f"No free port found between {preferred_port} and {last_port} on {host or '127.0.0.1'}.")


def _parse_port(value: int | str) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid port {value!r}. Use a number between 1 and 65535.") from exc
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    return port


if __name__ == "__main__":
    main()
