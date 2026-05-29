"""Serial CLI — interactive testing of serial-port operations.

Usage::

    python -m mcp_tools.tools.remote_board.cli --port COM3 send "ls"
    python -m mcp_tools.tools.remote_board.cli --list-ports
    python -m mcp_tools.tools.remote_board.cli --port COM3 send_expect "cmd" "prompt" 30
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys


async def _async_main(args: argparse.Namespace) -> None:
    from mcp_tools.tools.remote_board.serial import SerialConnection
    from mcp_tools.tools.remote_board.protocol import ConnectionConfig

    config = ConnectionConfig(
        protocol="serial",
        host=args.port,
        baudrate=args.baudrate,
        timeout=args.timeout,
    )
    conn = SerialConnection()
    await conn.connect(config)

    try:
        if args.action == "send":
            await conn.send(args.data.encode("utf-8"))
        elif args.action == "recv":
            data = await conn.recv(args.timeout)
            if args.hex:
                sys.stdout.buffer.write(data)
            else:
                print(data.decode("utf-8", errors="replace"))
        elif args.action == "send_expect":
            result = await conn.execute(args.data, args.timeout)
            print(result.output)
        else:
            print(f"Unknown action: {args.action}")
    finally:
        await conn.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(description="Serial CLI for MCP tools")
    parser.add_argument("--list-ports", action="store_true", help="List available ports")
    parser.add_argument("--port", default="/dev/ttyUSB0", help="Serial port")
    parser.add_argument("--baudrate", type=int, default=115200, help="Baud rate")
    parser.add_argument("--timeout", type=float, default=30.0, help="Timeout (s)")
    parser.add_argument("--hex", action="store_true", help="Hex dump output (recv)")
    parser.add_argument(
        "action",
        nargs="?",
        choices=["send", "recv", "send_expect"],
        help="Action to perform",
    )
    parser.add_argument("data", nargs="*", help="Command / data to send")
    args = parser.parse_args()

    if args.list_ports:
        try:
            import serial.tools.list_ports

            ports = serial.tools.list_ports.comports()
            for p in ports:
                print(f"{p.device} — {p.description}")
        except ImportError:
            print("pyserial not available; cannot list ports.")
        return

    if not args.action:
        parser.print_help()
        return

    args.data = " ".join(args.data)
    asyncio.run(_async_main(args))


if __name__ == "__main__":
    main()
