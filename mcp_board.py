#!/usr/bin/env python3
"""MCP Board CLI — sub-agent friendly wrapper for remote board operations.

Calls the FastMCP HTTP API (streamable-http) to control remote boards.
Sub-agents invoke this via bash — no MCP tool inheritance needed.

Usage:
    # Connect
    python3 mcp_board.py connect serial --host COM5 --baudrate 115200

    # Execute a command (auto-retries with Ctrl+C if terminal is busy)
    python3 mcp_board.py exec <connection_id> "ls"
    python3 mcp_board.py exec <connection_id> "cat /icarus/version"

    # Disconnect
    python3 mcp_board.py disconnect <connection_id>

    # Check connection state
    python3 mcp_board.py state <connection_id>
"""

from __future__ import annotations

import json
import os
import sys
import argparse
import subprocess
from typing import Any

import httpx

MCP_URL = os.environ.get("MCP_URL", "http://192.168.1.10:3456/mcp")


# ---------------------------------------------------------------------------
# MCP HTTP API helpers
# ---------------------------------------------------------------------------

def _sse_parse(response_text: str) -> dict[str, Any]:
    """Parse an SSE response and return the JSON body of the first message."""
    for line in response_text.splitlines():
        line = line.strip()
        if line.startswith("data: "):
            return json.loads(line[6:])
        # Sometimes FastMCP returns plain JSON without SSE framing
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
            resp = client.post(
                MCP_URL,
                json=payload,
                headers={"Accept": "application/json, text/event-stream"},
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
        return json.dumps(body["result"])  # fallback
    elif "error" in body:
        err = body["error"]
        code = err.get("code", "")
        msg = err.get("message", "unknown error")
        return f"MCP_ERROR (code {code}): {msg}"
    return f"UNKNOWN_RESPONSE: {resp.text[:500]}"


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------

def cmd_connect(args: argparse.Namespace) -> None:
    kwargs: dict[str, Any] = {"protocol": args.protocol, "timeout": args.timeout}
    if args.host:
        kwargs["host"] = args.host
    if args.port:
        kwargs["port"] = args.port
    if args.baudrate:
        kwargs["baudrate"] = args.baudrate
    if args.username:
        kwargs["username"] = args.username
    if args.password:
        kwargs["password"] = args.password

    result = _call_tool("board_connect", kwargs, timeout=args.timeout + 5)
    print(result)

    # On success, extract connection_id for sub-agent convenience
    if result.startswith("Connected:"):
        cid = result[len("Connected: "):]
        print(f"CONNECTION_ID={cid}", file=sys.stderr)


def cmd_exec(args: argparse.Namespace) -> None:
    """Execute a command.  If the output looks like a busy terminal
    (no prompt at end), send Ctrl+C first then retry."""
    command = args.command

    # Try up to 2 times (first attempt may hit a busy terminal)
    for attempt in range(2):
        result = _call_tool("board_execute", {
            "connection_id": args.connection_id,
            "command": command,
            "timeout_s": args.timeout,
        }, timeout=args.timeout + 5)

        # Filter out terminal artifacts for clean output
        lines = result.splitlines()
        # Remove echo lines (the command itself echoed back)
        clean_lines = [l for l in lines if l.strip() != command.strip()]
        # Remove empty shell prompt lines
        clean_lines = [l for l in clean_lines if l.strip() not in ("#", "$", ">", "# ", "$ ", "> ")]

        if clean_lines:
            print("\n".join(clean_lines))
        else:
            print(result)  # fallback: show raw

        # If the result looks like a command prompt is already shown,
        # we're done. Otherwise retry with Ctrl+C.
        if "#" in result or "$" in result or ">" in result:
            return

        # Send Ctrl+C and retry
        if attempt == 0:
            _call_tool("board_execute", {
                "connection_id": args.connection_id,
                "command": "\\x03",
                "timeout_s": 3,
            }, timeout=8)
            # Small delay via a no-op command to let terminal settle
            _call_tool("board_execute", {
                "connection_id": args.connection_id,
                "command": "",
                "timeout_s": 2,
            }, timeout=7)


def cmd_disconnect(args: argparse.Namespace) -> None:
    result = _call_tool("board_disconnect", {
        "connection_id": args.connection_id,
    })
    print(result)


def cmd_state(args: argparse.Namespace) -> None:
    """Check if a connection is alive by running a no-op."""
    result = _call_tool("board_execute", {
        "connection_id": args.connection_id,
        "command": "",
        "timeout_s": 5,
    }, timeout=10)
    if "not connected" in result.lower() or "No active" in result:
        print(f"DISCONNECTED: {args.connection_id}")
    else:
        print(f"CONNECTED: {args.connection_id}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="MCP Board CLI — call MCP board tools via HTTP",
        epilog="MCP_URL env var overrides the default server URL.",
    )
    sub = parser.add_subparsers(dest="command")

    # ---- connect ----
    p = sub.add_parser("connect", help="Connect to a remote board")
    p.add_argument("protocol", choices=["serial", "telnet", "ssh"])
    p.add_argument("--host", default="")
    p.add_argument("--port", type=int, default=22)
    p.add_argument("--baudrate", type=int, default=115200)
    p.add_argument("--username", default="")
    p.add_argument("--password", default="")
    p.add_argument("--timeout", type=float, default=30.0)
    p.set_defaults(func=cmd_connect)

    # ---- exec ----
    p = sub.add_parser("exec", help="Execute a command")
    p.add_argument("connection_id", help='e.g. "serial://COM5:22"')
    p.add_argument("command", help="Shell command to run")
    p.add_argument("--timeout", type=float, default=10.0)
    p.set_defaults(func=cmd_exec)

    # ---- disconnect ----
    p = sub.add_parser("disconnect", help="Disconnect")
    p.add_argument("connection_id")
    p.set_defaults(func=cmd_disconnect)

    # ---- state ----
    p = sub.add_parser("state", help="Check connection state")
    p.add_argument("connection_id")
    p.set_defaults(func=cmd_state)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    try:
        args.func(args)
    except Exception as e:
        print(f"CLI_ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
