"""Minimal JSON-RPC 2.0 stdio transport for Model Context Protocol (MCP)."""
from __future__ import annotations

import json
import logging
import sys
from typing import Any, Callable, TextIO

log = logging.getLogger(__name__)

DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "pocketpane-iphone-control", "version": "0.1.0"}


def _json_response(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _json_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {token}")


class McpStdioServer:
    """Dispatches MCP stdio JSON-RPC 2.0 requests to registered tool handlers."""

    def __init__(
        self,
        tools_provider: Callable[[], list[dict[str, Any]]],
        tool_caller: Callable[[str, dict[str, Any]], dict[str, Any]],
    ):
        self._tools_provider = tools_provider
        self._tool_caller = tool_caller

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Handle one parsed JSON-RPC object. Returns response dict or None for notifications."""
        if not isinstance(msg, dict):
            return _json_error(None, -32600, "Invalid Request")

        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params")
        if params is None:
            params = {}

        if not isinstance(method, str):
            return _json_error(req_id, -32600, "Invalid Request: missing method")

        # Notifications have no id and expect no response
        if "id" not in msg or req_id is None:
            return None

        if method == "initialize":
            if not isinstance(params, dict):
                return _json_error(req_id, -32602, "Invalid params: params must be an object")
            client_proto = params.get("protocolVersion")
            proto = str(client_proto or DEFAULT_PROTOCOL_VERSION)
            return _json_response(
                req_id,
                {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                },
            )

        if method == "ping":
            return _json_response(req_id, {})

        if method == "tools/list":
            return _json_response(req_id, {"tools": self._tools_provider()})

        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return _json_error(req_id, -32602, "Invalid params: missing tool name")
            name = params["name"]
            raw_args = params.get("arguments")
            args = {} if raw_args is None else raw_args
            if not isinstance(args, dict):
                return _json_error(req_id, -32602, "Invalid params: arguments must be an object")
            try:
                result = self._tool_caller(name, args)
            except KeyError:
                return _json_error(req_id, -32602, f"Unknown tool: {name}")
            except Exception as exc:
                log.exception("Tool %s crashed", name)
                result = {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                }
            return _json_response(req_id, result)

        return _json_error(req_id, -32601, f"Method not found: {method}")

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        """Read newline-delimited JSON-RPC messages from ``stdin`` and write responses to ``stdout``."""
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout

        while True:
            line = in_stream.readline()
            if not line:
                break
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw, parse_constant=_reject_json_constant)
            except ValueError as exc:
                resp = _json_error(None, -32700, f"Parse error: {exc}")
            else:
                resp = self.handle_message(msg)
            if resp is not None:
                try:
                    payload = json.dumps(resp, ensure_ascii=False, allow_nan=False) + "\n"
                except ValueError as exc:
                    err_id = resp.get("id") if isinstance(resp, dict) else None
                    payload = json.dumps(
                        _json_error(err_id, -32603, f"Internal error: {exc}"),
                        ensure_ascii=False,
                        allow_nan=False,
                    ) + "\n"
                try:
                    out_stream.write(payload)
                    out_stream.flush()
                except OSError:
                    break
