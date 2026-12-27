"""Entry point: ``python -m iphone_mirror.mcp_server`` (stdio MCP server)."""
from __future__ import annotations

import logging
import os
import signal
import sys

from ..control.backend import DeviceManager
from .protocol import McpStdioServer
from .tools import IphoneMcpToolkit


def _configure_stderr_logging() -> None:
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def main() -> int:
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    _configure_stderr_logging()
    manager = DeviceManager()
    if os.environ.get("POCKETPANE_ASK"):  # started by ai.py: the user is asked before what cannot be undone
        from .. import lang
        from .consent import AskingManager

        lang.use(os.environ["POCKETPANE_ASK"])
        manager = AskingManager()
    toolkit = IphoneMcpToolkit(manager)
    server = McpStdioServer(tools_provider=toolkit.list_tools, tool_caller=toolkit.call_tool)

    def _shutdown(*_args):
        manager.close()
        raise SystemExit(0)

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _shutdown)
            except (ValueError, OSError):
                pass

    try:
        server.serve(sys.stdin, sys.stdout)
    finally:
        manager.close()
        try:
            sys.stdout.flush()
        except OSError:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
