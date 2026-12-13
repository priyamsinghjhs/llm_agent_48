"""Main entrypoint for AuditStack 48 (FastAPI PWA+MCP, Streamlit multipage UI, or MCP stdio)."""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import uvicorn

from src.config import get_settings
from src.data.init_db import ensure_db
from src.mcp_server import run_stdio_server


def main(argv: list[str] | None = None) -> int:
    cfg = get_settings()
    parser = argparse.ArgumentParser(description="AuditStack 48 — Agent Stack 48 Hackathon Server")
    parser.add_argument("--host", default=cfg.host, help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=cfg.port, help="Bind port (default: 8080)")
    parser.add_argument(
        "--streamlit",
        action="store_true",
        help="Launch the 5-step multipage Streamlit UI (streamlit_app.py)",
    )
    parser.add_argument(
        "--mcp-stdio",
        action="store_true",
        help="Run as a standalone Model Context Protocol (MCP) stdio server",
    )
    args = parser.parse_args(argv)

    ensure_db()
    if args.mcp_stdio:
        run_stdio_server()
        return 0

    if args.streamlit:
        app_file = Path(__file__).resolve().parent / "streamlit_app.py"
        cmd = [
            sys.executable,
            "-m",
            "streamlit",
            "run",
            str(app_file),
            "--server.address",
            args.host,
            "--server.port",
            str(args.port),
            "--server.headless",
            "true",
            "--browser.gatherUsageStats",
            "false",
        ]
        return subprocess.call(cmd)

    uvicorn.run("src.server:app", host=args.host, port=args.port, reload=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
