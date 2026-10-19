#!/usr/bin/env python3
"""MCP Board CLI — sub-agent friendly wrapper for remote board operations.

Calls the FastMCP HTTP API (streamable-http) to control remote boards.
Sub-agents invoke this via bash — no MCP tool inheritance needed.

Usage:
    # SSH
    python3 -m mcp_tools.mcp_board ssh connect --host 192.168.1.1 --username root --password pw
    python3 -m mcp_tools.mcp_board ssh exec <connection_id> "ls"
    python3 -m mcp_tools.mcp_board ssh upload <connection_id> /local/file /remote/file
    python3 -m mcp_tools.mcp_board ssh download <connection_id> /remote/file /local/file
    python3 -m mcp_tools.mcp_board ssh disconnect <connection_id>

    # Serial
    python3 -m mcp_tools.mcp_board serial connect --port /dev/ttyUSB0 --baudrate 115200
    python3 -m mcp_tools.mcp_board serial send <connection_id> "ls\n"
    python3 -m mcp_tools.mcp_board serial read <connection_id> --timeout 5
    python3 -m mcp_tools.mcp_board serial disconnect <connection_id>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

import httpx

MCP_URL = os.environ.get("MCP_URL", "http://127.0.0.1:3456/mcp")
# Server token, required when the server config sets a non-empty `token`.
MCP_TOKEN = os.environ.get("MCP_TOKEN", "")


# ---------------------------------------------------------------------------
# MCP HTTP API helpers
# ---------------------------------------------------------------------------

def _sse_parse(response_text: str) -> dict[str, Any]:
    """Parse an SSE response and return the JSON body of the first message."""
    for line in response_text.splitlines():
        line = line.strip()
        if line.startswith("data: "):
            return json.loads(line[6:])
    # Try parsing as plain JSON
    try:
        return json.loads(response_text)
    except json.JSONDecodeError:
        return {"error": {"message": f"Unparseable response: {response_text[:300]}"}}


def _call_tool(name: str, arguments: dict[str, Any], timeout: float = 60.0) -> str:
    """Call an MCP tool.  Returns the text result or an error message."""
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }

    try:
        with httpx.Client() as client:
            headers = {"Accept": "application/json, text/event-stream"}
            if MCP_TOKEN:
                headers["X-MCP-Token"] = MCP_TOKEN
            resp = client.post(
                MCP_URL,
                json=payload,
                headers=headers,
                timeout=timeout,
            )
            resp.raise_for_status()
    except httpx.ConnectError as e:
        return f"CONNECT_ERROR: Cannot reach MCP server at {MCP_URL}: {e}"
    except httpx.TimeoutException:
        return f"TIMEOUT: MCP server at {MCP_URL} did not respond within {timeout}s"
    except httpx.HTTPStatusError as e:
        return f"HTTP_ERROR: {e.response.status_code} — {e.response.text[:300]}"
    except Exception as e:
        return f"UNEXPECTED_ERROR: {e}"

    body = _sse_parse(resp.text)

    if "result" in body:
        content = body["result"].get("content", [])
        texts = [c["text"] for c in content if c.get("type") == "text"]
        if texts:
            return "\n".join(texts)
        return json.dumps(body["result"])
    elif "error" in body:
        err = body["error"]
        code = err.get("code", "")
        msg = err.get("message", "unknown error")
        return f"MCP_ERROR (code {code}): {msg}"
    return f"UNKNOWN_RESPONSE: {resp.text[:500]}"


def _print_result(result: str) -> None:
    """Print result and extract CONNECTION_ID on success."""
    print(result)
    first = result.splitlines()[0] if result.splitlines() else ""
    if first.startswith("Connected:"):
        cid = first[len("Connected: "):].strip()
        print(f"CONNECTION_ID={cid}", file=sys.stderr)


# ---------------------------------------------------------------------------
# SSH commands
# ---------------------------------------------------------------------------

def cmd_ssh_connect(args: argparse.Namespace) -> None:
    kwargs: dict[str, Any] = {
        "host": args.host,
        "port": args.port,
        "timeout": args.timeout,
    }
    if args.username:
        kwargs["username"] = args.username
    if args.password:
        kwargs["password"] = args.password

    result = _call_tool("ssh_connect", kwargs, timeout=args.timeout + 5)
    _print_result(result)


def cmd_ssh_exec(args: argparse.Namespace) -> None:
    result = _call_tool("ssh_execute", {
        "connection_id": args.connection_id,
        "command": args.command,
        "timeout_s": args.timeout,
    }, timeout=args.timeout + 5)
    print(result)


def cmd_ssh_upload(args: argparse.Namespace) -> None:
    result = _call_tool("ssh_upload", {
        "connection_id": args.connection_id,
        "local_path": args.local_path,
        "remote_path": args.remote_path,
    }, timeout=args.timeout + 5)
    print(result)


def cmd_ssh_download(args: argparse.Namespace) -> None:
    result = _call_tool("ssh_download", {
        "connection_id": args.connection_id,
        "remote_path": args.remote_path,
        "local_path": args.local_path,
    }, timeout=args.timeout + 5)
    print(result)


def cmd_ssh_disconnect(args: argparse.Namespace) -> None:
    result = _call_tool("ssh_disconnect", {
        "connection_id": args.connection_id,
    })
    print(result)


# ---------------------------------------------------------------------------
# Serial commands
# ---------------------------------------------------------------------------

def cmd_serial_connect(args: argparse.Namespace) -> None:
    # serial_connect takes no ``timeout`` argument (the tool signature is
    # ``port, baudrate, capture_file``); passing one fails validation.
    kwargs: dict[str, Any] = {
        "port": args.port,
        "baudrate": args.baudrate,
    }
    result = _call_tool("serial_connect", kwargs, timeout=args.timeout + 5)
    _print_result(result)


def cmd_serial_send(args: argparse.Namespace) -> None:
    result = _call_tool("serial_send", {
        "connection_id": args.connection_id,
        "data": args.data,
    }, timeout=args.timeout + 5)
    print(result)


def cmd_serial_read(args: argparse.Namespace) -> None:
    result = _call_tool("serial_read", {
        "connection_id": args.connection_id,
        "timeout_s": args.timeout,
    }, timeout=args.timeout + 5)
    print(result)


def cmd_serial_disconnect(args: argparse.Namespace) -> None:
    result = _call_tool("serial_disconnect", {
        "connection_id": args.connection_id,
    })
    print(result)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="MCP Board CLI — call MCP board tools via HTTP",
        epilog="MCP_URL env var overrides the default server URL.",
    )
    sub = parser.add_subparsers(dest="protocol")

    # ---- ssh ----
    ssh = sub.add_parser("ssh", help="SSH operations")
    ssh_sub = ssh.add_subparsers(dest="ssh_cmd")

    p = ssh_sub.add_parser("connect", help="Connect via SSH")
    p.add_argument("--host", required=True)
    p.add_argument("--port", type=int, default=22)
    p.add_argument("--username", default="")
    p.add_argument("--password", default="")
    p.add_argument("--timeout", type=float, default=30.0)
    p.set_defaults(func=cmd_ssh_connect)

    p = ssh_sub.add_parser("exec", help="Execute a command")
    p.add_argument("connection_id")
    p.add_argument("command")
    p.add_argument("--timeout", type=float, default=30.0)
    p.set_defaults(func=cmd_ssh_exec)

    p = ssh_sub.add_parser("upload", help="Upload a file")
    p.add_argument("connection_id")
    p.add_argument("local_path")
    p.add_argument("remote_path")
    p.add_argument("--timeout", type=float, default=60.0)
    p.set_defaults(func=cmd_ssh_upload)

    p = ssh_sub.add_parser("download", help="Download a file")
    p.add_argument("connection_id")
    p.add_argument("remote_path")
    p.add_argument("local_path")
    p.add_argument("--timeout", type=float, default=60.0)
    p.set_defaults(func=cmd_ssh_download)

    p = ssh_sub.add_parser("disconnect", help="Disconnect SSH")
    p.add_argument("connection_id")
    p.set_defaults(func=cmd_ssh_disconnect)

    # ---- serial ----
    ser = sub.add_parser("serial", help="Serial port operations")
    ser_sub = ser.add_subparsers(dest="serial_cmd")

    p = ser_sub.add_parser("connect", help="Connect to serial port")
    p.add_argument("--port", default="/dev/ttyUSB0")
    p.add_argument("--baudrate", type=int, default=115200)
    p.add_argument("--timeout", type=float, default=30.0)
    p.set_defaults(func=cmd_serial_connect)

    p = ser_sub.add_parser("send", help="Send data to serial port")
    p.add_argument("connection_id")
    p.add_argument("data")
    p.add_argument("--timeout", type=float, default=10.0)
    p.set_defaults(func=cmd_serial_send)

    p = ser_sub.add_parser("read", help="Read data from serial port")
    p.add_argument("connection_id")
    p.add_argument("--timeout", type=float, default=5.0)
    p.set_defaults(func=cmd_serial_read)

    p = ser_sub.add_parser("disconnect", help="Disconnect serial port")
    p.add_argument("connection_id")
    p.set_defaults(func=cmd_serial_disconnect)

    args = parser.parse_args()
    if not hasattr(args, "func"):
        parser.print_help()
        sys.exit(1)

    try:
        args.func(args)
    except Exception as e:
        print(f"CLI_ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
