#!/usr/bin/env python3
"""MCP Board CLI — sub-agent friendly wrapper for remote board operations.

Calls the FastMCP HTTP API (streamable-http) to control remote boards.
Sub-agents invoke this via bash — no MCP tool inheritance needed.

Usage:
    python3 -m mcp_tools.mcp_board host-status [--target-host 192.168.1.1]
    python3 -m mcp_tools.mcp_board ssh connect --host 192.168.1.1 --username root --password pw
    python3 -m mcp_tools.mcp_board ssh exec <connection_id> "ls"
    python3 -m mcp_tools.mcp_board ssh shell-open <connection_id>
    python3 -m mcp_tools.mcp_board ssh shell-exec <connection_id> "cd /tmp && pwd"
    python3 -m mcp_tools.mcp_board serial status COM3
    python3 -m mcp_tools.mcp_board serial connect --port COM3 --baudrate 115200
    python3 -m mcp_tools.mcp_board serial expect-send COM3 --pre "Hit any key" --send " " --post "=>"
    python3 -m mcp_tools.mcp_board serial execute COM3 "uname -a"
    python3 -m mcp_tools.mcp_board serial set-baud COM3 921600
    python3 -m mcp_tools.mcp_board sc tftp start
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

MCP_URL = os.environ.get("MCP_URL", "http://127.0.0.1:3456/mcp")
MCP_TOKEN = os.environ.get("MCP_TOKEN", "")
MCP_TESTPC = os.environ.get("MCP_TESTPC", "")
MCP_CLIENT_ID = os.environ.get("MCP_CLIENT_ID", "")


class ToolCallError(RuntimeError):
    """Raised when an MCP HTTP or tool call fails (including ``isError: true``)."""


# ---------------------------------------------------------------------------
# MCP HTTP API helpers
# ---------------------------------------------------------------------------


def _sse_parse(response_text: str) -> dict[str, Any]:
    """Parse an SSE stream (single/multi-line ``data:`` events) or plain JSON.

    Supports both ``data: <json>`` and ``data:<json>`` without a space, as well
    as multi-line JSON events terminated by blank lines.  When multiple events
    are present, returns the last parsed JSON-RPC response payload.
    """
    events: list[dict[str, Any]] = []
    data_lines: list[str] = []

    def _flush() -> None:
        if not data_lines:
            return
        raw = "\n".join(data_lines).strip()
        data_lines.clear()
        if not raw:
            return
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return
        if isinstance(parsed, dict):
            events.append(parsed)

    for line in response_text.splitlines():
        stripped = line.strip()
        if not stripped:
            _flush()
            continue
        if stripped.startswith("data:"):
            data_lines.append(stripped[5:].lstrip())
    _flush()

    for payload in reversed(events):
        if "result" in payload or "error" in payload:
            return payload
    if events:
        return events[-1]

    try:
        return json.loads(response_text)
    except json.JSONDecodeError:
        return {"error": {"message": f"Unparseable response: {response_text[:300]}"}}


def _call_tool(name: str, arguments: dict[str, Any], timeout: float = 60.0) -> str:
    """Call an MCP tool. Raises :class:`ToolCallError` on HTTP/MCP/isError failures."""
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
            if MCP_TESTPC:
                headers["X-TestPC"] = MCP_TESTPC
            if MCP_CLIENT_ID:
                headers["X-Client-ID"] = MCP_CLIENT_ID
            resp = client.post(
                MCP_URL,
                json=payload,
                headers=headers,
                timeout=timeout,
            )
            resp.raise_for_status()
    except httpx.ConnectError as e:
        raise ToolCallError(
            f"CONNECT_ERROR: Cannot reach MCP server at {MCP_URL}: {e}"
        ) from e
    except httpx.TimeoutException as e:
        raise ToolCallError(
            f"TIMEOUT: MCP server at {MCP_URL} did not respond within {timeout}s"
        ) from e
    except httpx.HTTPStatusError as e:
        raise ToolCallError(
            f"HTTP_ERROR: {e.response.status_code} — {e.response.text[:300]}"
        ) from e
    except Exception as e:
        raise ToolCallError(f"UNEXPECTED_ERROR: {e}") from e

    body = _sse_parse(resp.text)

    if "result" in body:
        result_obj = body["result"]
        content = result_obj.get("content", [])
        texts = [c["text"] for c in content if c.get("type") == "text"]
        text_out = "\n".join(texts) if texts else json.dumps(result_obj)
        if result_obj.get("isError"):
            raise ToolCallError(text_out)
        return text_out
    if "error" in body:
        err = body["error"]
        code = err.get("code", "")
        msg = err.get("message", "unknown error")
        raise ToolCallError(f"MCP_ERROR (code {code}): {msg}")
    raise ToolCallError(f"UNKNOWN_RESPONSE: {resp.text[:500]}")


def _print_result(result: str) -> None:
    """Print result and extract CONNECTION_ID on success."""
    print(result)
    first = result.splitlines()[0] if result.splitlines() else ""
    if first.startswith("Connected:"):
        cid = first[len("Connected: ") :].strip()
        print(f"CONNECTION_ID={cid}", file=sys.stderr)


def _parse_tri_bool(value: str | None) -> bool | None:
    if value is None:
        return None
    low = value.strip().lower()
    if low in ("1", "true", "yes", "on", "high"):
        return True
    if low in ("0", "false", "no", "off", "low"):
        return False
    raise ValueError(f"Invalid boolean flag value: {value!r}")


# ---------------------------------------------------------------------------
# Host discovery command
# ---------------------------------------------------------------------------


def cmd_host_status(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "host_status",
            {"target_host": args.target_host},
            timeout=args.timeout + 5,
        )
    )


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
    if args.private_key:
        kwargs["private_key"] = args.private_key

    _print_result(_call_tool("ssh_connect", kwargs, timeout=args.timeout + 5))


def cmd_ssh_exec(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "ssh_execute",
            {
                "connection_id": args.connection_id,
                "command": args.command,
                "timeout_s": args.timeout,
            },
            timeout=args.timeout + 5,
        )
    )


def cmd_ssh_shell_open(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "ssh_shell_open",
            {
                "connection_id": args.connection_id,
                "term": args.term,
                "wait_s": args.wait,
            },
            timeout=args.wait + 10,
        )
    )


def cmd_ssh_shell_exec(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "ssh_shell_exec",
            {
                "connection_id": args.connection_id,
                "command": args.command,
                "prompt_pattern": args.prompt,
                "timeout_s": args.timeout,
            },
            timeout=args.timeout + 5,
        )
    )


def cmd_ssh_shell_send(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "ssh_shell_send",
            {
                "connection_id": args.connection_id,
                "data": args.data,
                "read_timeout_s": args.read_timeout,
            },
            timeout=args.read_timeout + 5,
        )
    )


def cmd_ssh_shell_close(args: argparse.Namespace) -> None:
    print(_call_tool("ssh_shell_close", {"connection_id": args.connection_id}))


def cmd_ssh_upload(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "ssh_upload",
            {
                "connection_id": args.connection_id,
                "local_path": args.local_path,
                "remote_path": args.remote_path,
            },
            timeout=args.timeout + 5,
        )
    )


def cmd_ssh_download(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "ssh_download",
            {
                "connection_id": args.connection_id,
                "remote_path": args.remote_path,
                "local_path": args.local_path,
            },
            timeout=args.timeout + 5,
        )
    )


def cmd_ssh_relay_upload(args: argparse.Namespace) -> None:
    kwargs: dict[str, Any] = {
        "connection_id": args.connection_id,
        "source_path": args.source_path,
        "remote_path": args.remote_path,
        "timeout_s": args.timeout,
    }
    if args.source_host:
        kwargs["source_host"] = args.source_host
    if args.source_user:
        kwargs["source_username"] = args.source_user
    if args.source_password:
        kwargs["source_password"] = args.source_password
    if args.source_port:
        kwargs["source_port"] = args.source_port
    print(_call_tool("ssh_relay_upload", kwargs, timeout=args.timeout + 10))


def cmd_ssh_disconnect(args: argparse.Namespace) -> None:
    print(_call_tool("ssh_disconnect", {"connection_id": args.connection_id}))


# ---------------------------------------------------------------------------
# Serial commands
# ---------------------------------------------------------------------------


def cmd_serial_status(args: argparse.Namespace) -> None:
    print(_call_tool("serial_status", {"port": args.port}))


def cmd_serial_connect(args: argparse.Namespace) -> None:
    kwargs: dict[str, Any] = {
        "port": args.port,
        "baudrate": args.baudrate,
        "capture_file": args.capture_file,
        "line_ending": args.line_ending,
        "reconnect_grace_s": args.reconnect_grace,
    }
    if args.dtr is not None:
        kwargs["dtr"] = _parse_tri_bool(args.dtr)
    if args.rts is not None:
        kwargs["rts"] = _parse_tri_bool(args.rts)

    _print_result(_call_tool("serial_connect", kwargs, timeout=args.timeout + 5))


def cmd_serial_execute(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "serial_execute",
            {
                "connection_id": args.connection_id,
                "command": args.command,
                "timeout_s": args.timeout,
            },
            timeout=args.timeout + 5,
        )
    )


def cmd_serial_expect_send(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "serial_expect_send",
            {
                "connection_id": args.connection_id,
                "pre_pattern": args.pre,
                "send_data": args.send,
                "post_pattern": args.post,
                "timeout_s": args.timeout,
                "legacy_match": args.legacy,
                "append_line_ending": args.append_line_ending,
            },
            timeout=args.timeout * 2 + 10,
        )
    )


def cmd_serial_send(args: argparse.Namespace) -> None:
    kwargs: dict[str, Any] = {
        "connection_id": args.connection_id,
        "data": args.data,
    }
    if args.timeout is not None:
        kwargs["timeout_s"] = args.timeout
    print(_call_tool("serial_send", kwargs, timeout=(args.timeout or 30.0) + 5))


def cmd_serial_read(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "serial_read",
            {"connection_id": args.connection_id, "timeout_s": args.timeout},
            timeout=args.timeout + 5,
        )
    )


def cmd_serial_set_baud(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "serial_set_baud",
            {"connection_id": args.connection_id, "baudrate": args.baudrate},
        )
    )


def cmd_serial_disconnect(args: argparse.Namespace) -> None:
    print(_call_tool("serial_disconnect", {"connection_id": args.connection_id}))


# ---------------------------------------------------------------------------
# sc_board plugin commands
# ---------------------------------------------------------------------------


def cmd_sc_tftp(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "tftp_control",
            {"action": args.action, "directory": args.directory},
        )
    )


def cmd_sc_tunnel(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "tunnel_control",
            {"action": args.action, "password": args.password},
        )
    )


def cmd_sc_file_pull(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "file_pull",
            {
                "source_path": args.source_path,
                "password": args.password,
                "local_name": args.local_name,
            },
            timeout=args.timeout + 10,
        )
    )


def cmd_sc_file_get(args: argparse.Namespace) -> None:
    raw = _call_tool(
        "file_get",
        {
            "filename": args.filename,
            "max_bytes": args.max_bytes,
            "offset": args.offset,
            "tail_bytes": args.tail_bytes,
        },
    )
    if args.out:
        data = json.loads(raw)
        Path(args.out).write_bytes(base64.b64decode(data["content_b64"]))
        print(f"Wrote {data['size']} bytes to {args.out}")
    else:
        print(raw)


def cmd_sc_poe(args: argparse.Namespace) -> None:
    print(
        _call_tool(
            "poe_control",
            {
                "action": args.action,
                "ports": args.ports or None,
                "serial": args.serial,
                "ip": args.ip,
            },
        )
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="MCP Board CLI — call MCP board tools via HTTP",
        epilog="MCP_URL / MCP_TOKEN / MCP_TESTPC / MCP_CLIENT_ID env vars configure transport.",
    )
    sub = parser.add_subparsers(dest="protocol")

    # ---- host-status ----
    hs = sub.add_parser("host-status", help="Discover serial ports, IPs, staging_dir")
    hs.add_argument("--target-host", default="")
    hs.add_argument("--timeout", type=float, default=10.0)
    hs.set_defaults(func=cmd_host_status)

    # ---- ssh ----
    ssh = sub.add_parser("ssh", help="SSH operations")
    ssh_sub = ssh.add_subparsers(dest="ssh_cmd")

    p = ssh_sub.add_parser("connect", help="Connect via SSH")
    p.add_argument("--host", required=True)
    p.add_argument("--port", type=int, default=22)
    p.add_argument("--username", default="")
    p.add_argument("--password", default="")
    p.add_argument("--private-key", default="")
    p.add_argument("--timeout", type=float, default=30.0)
    p.set_defaults(func=cmd_ssh_connect)

    p = ssh_sub.add_parser("exec", help="Execute a single command via exec_command")
    p.add_argument("connection_id")
    p.add_argument("command")
    p.add_argument("--timeout", type=float, default=30.0)
    p.set_defaults(func=cmd_ssh_exec)

    p = ssh_sub.add_parser("shell-open", help="Open persistent PTY shell session")
    p.add_argument("connection_id")
    p.add_argument("--term", default="vt100")
    p.add_argument("--wait", type=float, default=1.0)
    p.set_defaults(func=cmd_ssh_shell_open)

    p = ssh_sub.add_parser("shell-exec", help="Run command inside persistent PTY shell")
    p.add_argument("connection_id")
    p.add_argument("command")
    p.add_argument("--prompt", default="")
    p.add_argument("--timeout", type=float, default=30.0)
    p.set_defaults(func=cmd_ssh_shell_exec)

    p = ssh_sub.add_parser("shell-send", help="Send raw text/Ctrl keys to PTY shell")
    p.add_argument("connection_id")
    p.add_argument("data", default="", nargs="?")
    p.add_argument("--read-timeout", type=float, default=0.5)
    p.set_defaults(func=cmd_ssh_shell_send)

    p = ssh_sub.add_parser("shell-close", help="Close persistent PTY shell")
    p.add_argument("connection_id")
    p.set_defaults(func=cmd_ssh_shell_close)

    p = ssh_sub.add_parser("upload", help="Upload a file (inside staging_dir)")
    p.add_argument("connection_id")
    p.add_argument("local_path")
    p.add_argument("remote_path")
    p.add_argument("--timeout", type=float, default=60.0)
    p.set_defaults(func=cmd_ssh_upload)

    p = ssh_sub.add_parser("download", help="Download a file (inside staging_dir)")
    p.add_argument("connection_id")
    p.add_argument("remote_path")
    p.add_argument("local_path")
    p.add_argument("--timeout", type=float, default=60.0)
    p.set_defaults(func=cmd_ssh_download)

    p = ssh_sub.add_parser("relay-upload", help="Relay upload from build server")
    p.add_argument("connection_id")
    p.add_argument("source_path")
    p.add_argument("remote_path")
    p.add_argument("--source-host", default="")
    p.add_argument("--source-user", default="")
    p.add_argument("--source-password", default="")
    p.add_argument("--source-port", type=int, default=0)
    p.add_argument("--timeout", type=float, default=60.0)
    p.set_defaults(func=cmd_ssh_relay_upload)

    p = ssh_sub.add_parser("disconnect", help="Disconnect SSH")
    p.add_argument("connection_id")
    p.set_defaults(func=cmd_ssh_disconnect)

    # ---- serial ----
    ser = sub.add_parser("serial", help="Serial port operations")
    ser_sub = ser.add_subparsers(dest="serial_cmd")

    p = ser_sub.add_parser("status", help="Inspect serial port status safely")
    p.add_argument("port")
    p.set_defaults(func=cmd_serial_status)

    p = ser_sub.add_parser("connect", help="Connect to serial port")
    p.add_argument("--port", default="/dev/ttyUSB0")
    p.add_argument("--baudrate", type=int, default=115200)
    p.add_argument("--capture-file", default="")
    p.add_argument("--line-ending", default="\n")
    p.add_argument("--dtr", default=None)
    p.add_argument("--rts", default=None)
    p.add_argument("--reconnect-grace", type=float, default=0.0)
    p.add_argument("--timeout", type=float, default=30.0)
    p.set_defaults(func=cmd_serial_connect)

    p = ser_sub.add_parser("execute", help="Execute command on serial console")
    p.add_argument("connection_id")
    p.add_argument("command")
    p.add_argument("--timeout", type=float, default=30.0)
    p.set_defaults(func=cmd_serial_execute)

    p = ser_sub.add_parser("expect-send", help="Wait, send, wait on serial port")
    p.add_argument("connection_id")
    p.add_argument("--pre", default="")
    p.add_argument("--send", default="")
    p.add_argument("--post", default="")
    p.add_argument("--timeout", type=float, default=10.0)
    p.add_argument("--legacy", action="store_true")
    p.add_argument("--append-line-ending", action="store_true")
    p.set_defaults(func=cmd_serial_expect_send)

    p = ser_sub.add_parser("send", help="Send data to serial port")
    p.add_argument("connection_id")
    p.add_argument("data")
    p.add_argument("--timeout", type=float, default=None)
    p.set_defaults(func=cmd_serial_send)

    p = ser_sub.add_parser("read", help="Read data from serial port")
    p.add_argument("connection_id")
    p.add_argument("--timeout", type=float, default=5.0)
    p.set_defaults(func=cmd_serial_read)

    p = ser_sub.add_parser("set-baud", help="Change baud rate in place")
    p.add_argument("connection_id")
    p.add_argument("baudrate", type=int)
    p.set_defaults(func=cmd_serial_set_baud)

    p = ser_sub.add_parser("disconnect", help="Disconnect serial port")
    p.add_argument("connection_id")
    p.set_defaults(func=cmd_serial_disconnect)

    # ---- sc_board ----
    sc = sub.add_parser("sc", help="sc_board plugin operations")
    sc_sub = sc.add_subparsers(dest="sc_cmd")

    p = sc_sub.add_parser("tftp", help="Control TFTPD32 server")
    p.add_argument("action", choices=["start", "stop", "status"])
    p.add_argument("--directory", default="")
    p.set_defaults(func=cmd_sc_tftp)

    p = sc_sub.add_parser("tunnel", help="Control SSH reverse tunnel")
    p.add_argument("action", choices=["start", "stop", "status"])
    p.add_argument("--password", default="")
    p.set_defaults(func=cmd_sc_tunnel)

    p = sc_sub.add_parser("file-pull", help="Pull artifact from build server")
    p.add_argument("source_path")
    p.add_argument("--password", default="")
    p.add_argument("--local-name", default="")
    p.add_argument("--timeout", type=float, default=600.0)
    p.set_defaults(func=cmd_sc_file_pull)

    p = sc_sub.add_parser("file-get", help="Read file from staging_dir")
    p.add_argument("filename")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--tail-bytes", type=int, default=0)
    p.add_argument("--max-bytes", type=int, default=64 * 1024 * 1024)
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_sc_file_get)

    p = sc_sub.add_parser("poe", help="Control TP-LINK PoE switch ports (1-4)")
    p.add_argument("action", choices=["status", "on", "off", "cycle", "linkrate"])
    p.add_argument("--ports", default="", help="Comma-separated PoE ports 1-4 (e.g. 1,2)")
    p.add_argument("--serial", default="", help="Target serial port mapped in poe_ports")
    p.add_argument("--ip", default="", help="Target board IP mapped in poe_ports")
    p.set_defaults(func=cmd_sc_poe)

    return parser


def main() -> None:
    parser = build_parser()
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
