"""Remote board MCP tools — register 5 tools for board management.

Tools:
  - ``board_connect``
  - ``board_disconnect``
  - ``board_execute``
  - ``board_upload``
  - ``board_download``
"""

from __future__ import annotations

import logging

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ProtocolConnection,
    get_connection,
    save_connection,
    disconnect_all_connections as _disconnect_all,
)

logger = logging.getLogger(__name__)


def register(mcp: FastMCP) -> None:
    """Register remote board tools on the FastMCP instance."""

    @mcp.tool(name="board_connect")
    async def board_connect(
        protocol: str,
        host: str = "",
        port: int = 22,
        username: str = "",
        password: str = "",
        baudrate: int = 115200,
        timeout: float = 30.0,
    ) -> str:
        """Open a connection to a remote board.

        Args:
            protocol: One of ``ssh``, ``serial``, ``telnet``.
            host: Hostname or IP (not needed for serial).
            port: Port number.
            username: Login username.
            password: Login password.
            baudrate: Serial baud rate (serial only).
            timeout: Connection / command timeout in seconds.
        """
        config = ConnectionConfig(
            protocol=protocol,  # type: ignore[arg-type]
            host=host,
            port=port,
            username=username,
            password=password,
            baudrate=baudrate,
            timeout=timeout,
        )

        conn = _create_connection(protocol)
        if conn is None:
            raise ToolError(f"Unsupported protocol: {protocol}")

        try:
            await conn.connect(config)
        except Exception as exc:
            raise ToolError(f"Connection failed: {exc}") from exc

        cid = f"{protocol}://{host or 'local'}:{port}"
        save_connection(cid, conn)
        logger.info("Connected: %s", cid)
        return f"Connected: {cid}"

    @mcp.tool(name="board_disconnect")
    async def board_disconnect(connection_id: str) -> str:
        """Close an open board connection.

        Args:
            connection_id: The connection ID returned by ``board_connect``.
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        try:
            await conn.disconnect()
        except Exception as exc:
            raise ToolError(f"Disconnect failed: {exc}") from exc

        logger.info("Disconnected: %s", connection_id)
        return f"Disconnected: {connection_id}"

    @mcp.tool(name="board_execute")
    async def board_execute(
        connection_id: str,
        command: str,
        timeout_s: float = 30.0,
    ) -> str:
        """Execute a command on the board and return the output.

        Args:
            connection_id: Active connection ID.
            command: Shell command to run.
            timeout_s: Timeout in seconds (default 30).
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        try:
            result = await conn.execute(command, timeout_s)
        except Exception as exc:
            raise ToolError(f"Execution failed: {exc}") from exc

        output = result.output
        if result.timed_out:
            output += f"\n[Timed out after {timeout_s}s]"
        return output or "(empty output)"

    @mcp.tool(name="board_upload")
    async def board_upload(
        connection_id: str,
        local_path: str,
        remote_path: str,
    ) -> str:
        """Upload a file to the board.

        Args:
            connection_id: Active connection ID.
            local_path: Path on the local machine.
            remote_path: Destination path on the board.
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        try:
            result = await conn.upload(local_path, remote_path)
        except Exception as exc:
            raise ToolError(f"Upload failed: {exc}") from exc

        return (
            f"Uploaded {result.bytes_transferred} bytes "
            f"in {result.duration_ms:.0f} ms"
        )

    @mcp.tool(name="board_download")
    async def board_download(
        connection_id: str,
        remote_path: str,
        local_path: str,
    ) -> str:
        """Download a file from the board.

        Args:
            connection_id: Active connection ID.
            remote_path: Path on the board.
            local_path: Destination on the local machine.
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        try:
            result = await conn.download(remote_path, local_path)
        except Exception as exc:
            raise ToolError(f"Download failed: {exc}") from exc

        return (
            f"Downloaded {result.bytes_transferred} bytes "
            f"in {result.duration_ms:.0f} ms"
        )


def _create_connection(protocol: str) -> ProtocolConnection | None:
    """Factory: return a connection instance for *protocol*."""
    if protocol == "serial":
        from mcp_tools.tools.remote_board.serial import SerialConnection

        return SerialConnection()
    elif protocol == "ssh":
        from mcp_tools.tools.remote_board.ssh import SSHConnection

        return SSHConnection()
    elif protocol == "telnet":
        from mcp_tools.tools.remote_board.telnet import TelnetConnection

        return TelnetConnection()
    return None
