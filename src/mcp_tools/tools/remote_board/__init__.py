"""Remote board MCP tools — protocol-specific tools for SSH and Serial.

Tools:
  SSH:
    - ``ssh_connect``
    - ``ssh_disconnect``
    - ``ssh_execute``
    - ``ssh_upload``
    - ``ssh_download``
    - ``ssh_relay_upload``
  Serial:
    - ``serial_connect``
    - ``serial_disconnect``
    - ``serial_send``
    - ``serial_read``
"""

from __future__ import annotations

import logging

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    get_connection,
    save_connection,
)

logger = logging.getLogger(__name__)


def register(mcp: FastMCP) -> None:
    """Register remote board tools on the FastMCP instance."""

    # ------------------------------------------------------------------ #
    #  SSH tools
    # ------------------------------------------------------------------ #

    @mcp.tool(name="ssh_connect")
    async def ssh_connect(
        host: str,
        port: int = 22,
        username: str = "",
        password: str = "",
        timeout: float = 30.0,
    ) -> str:
        """Open an SSH connection to a remote board.

        Args:
            host: Hostname or IP address.
            port: SSH port (default 22).
            username: Login username.
            password: Login password.
            timeout: Connection timeout in seconds.
        """
        from mcp_tools.tools.remote_board.ssh import SSHConnection

        config = ConnectionConfig(
            protocol="ssh",
            host=host,
            port=port,
            username=username,
            password=password,
            timeout=timeout,
        )

        conn = SSHConnection()
        try:
            await conn.connect(config)
        except Exception as exc:
            raise ToolError(f"SSH connection failed: {exc}") from exc

        cid = f"ssh://{host}:{port}"
        save_connection(cid, conn)
        logger.info("SSH connected: %s", cid)
        return f"Connected: {cid}"

    @mcp.tool(name="ssh_disconnect")
    async def ssh_disconnect(connection_id: str) -> str:
        """Close an open SSH connection.

        Args:
            connection_id: The connection ID returned by ``ssh_connect``.
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        try:
            await conn.disconnect()
        except Exception as exc:
            raise ToolError(f"Disconnect failed: {exc}") from exc

        logger.info("SSH disconnected: %s", connection_id)
        return f"Disconnected: {connection_id}"

    @mcp.tool(name="ssh_execute")
    async def ssh_execute(
        connection_id: str,
        command: str,
        timeout_s: float = 30.0,
    ) -> str:
        """Execute a command on the remote board via SSH and return the output.

        Waits for the command to finish and returns stdout, stderr, and exit code.

        Args:
            connection_id: Active SSH connection ID.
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

        output = result.output.strip("\r\n")
        if result.timed_out:
            output += f"\n[Timed out after {timeout_s}s]"
        if result.exit_code is not None:
            output += f"\n[exit_code={result.exit_code}]"
        return output or "(empty output)"

    @mcp.tool(name="ssh_upload")
    async def ssh_upload(
        connection_id: str,
        local_path: str,
        remote_path: str,
    ) -> str:
        """Upload a file located on the Windows MCP server host.

        Uses SFTP with traditional SCP fallback. Paths are resolved on the
        MCP server host, not on the caller host. For an Ubuntu caller path
        such as ``/home/...``, use ``ssh_relay_upload`` instead.

        Args:
            connection_id: Active SSH connection ID.
            local_path: Path on the machine running this MCP server.
            remote_path: Destination path on the remote board.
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

    @mcp.tool(name="ssh_download")
    async def ssh_download(
        connection_id: str,
        remote_path: str,
        local_path: str,
    ) -> str:
        """Download a file onto the Windows MCP server host.

        Uses SFTP with traditional SCP fallback. Paths are resolved on the
        MCP server host, not on the caller host.

        Args:
            connection_id: Active SSH connection ID.
            remote_path: Path on the remote board.
            local_path: Destination on the machine running this MCP server.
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

    @mcp.tool(name="ssh_relay_upload")
    async def ssh_relay_upload(
        connection_id: str,
        source_host: str,
        source_username: str,
        source_path: str,
        remote_path: str,
        source_password: str = "",
        source_port: int = 22,
        timeout_s: float = 60.0,
    ) -> dict:
        """Relay a file from an Ubuntu SSH host to the connected ARM target.

        The Windows MCP server pulls ``source_path`` from Ubuntu using
        traditional SCP, stores it only in a temporary directory, then uploads
        it through the active ARM ``connection_id``. The temporary copy is
        always deleted. Source credentials are used only for this call.
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        from mcp_tools.tools.remote_board.relay import relay_upload

        try:
            return await relay_upload(
                conn,
                source_host=source_host,
                source_port=source_port,
                source_username=source_username,
                source_password=source_password,
                source_path=source_path,
                target_path=remote_path,
                timeout=timeout_s,
            )
        except Exception as exc:
            raise ToolError(f"SSH relay upload failed: {exc}") from exc

    # ------------------------------------------------------------------ #
    #  Serial tools
    # ------------------------------------------------------------------ #

    @mcp.tool(name="serial_connect")
    async def serial_connect(
        port: str = "/dev/ttyUSB0",
        baudrate: int = 115200,
        timeout: float = 30.0,
    ) -> str:
        """Open a serial port connection.

        Args:
            port: Serial port device path (e.g. ``/dev/ttyUSB0``, ``COM5``).
            baudrate: Baud rate (default 115200).
            timeout: Read/write timeout in seconds.
        """
        from mcp_tools.tools.remote_board.serial import SerialConnection

        config = ConnectionConfig(
            protocol="serial",
            host=port,
            baudrate=baudrate,
            timeout=timeout,
        )

        conn = SerialConnection()
        try:
            await conn.connect(config)
        except Exception as exc:
            raise ToolError(f"Serial connection failed: {exc}") from exc

        cid = f"serial://{port}:{baudrate}"
        save_connection(cid, conn)
        logger.info("Serial connected: %s", cid)
        return f"Connected: {cid}"

    @mcp.tool(name="serial_disconnect")
    async def serial_disconnect(connection_id: str) -> str:
        """Close a serial port connection.

        Args:
            connection_id: The connection ID returned by ``serial_connect``.
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        try:
            await conn.disconnect()
        except Exception as exc:
            raise ToolError(f"Disconnect failed: {exc}") from exc

        logger.info("Serial disconnected: %s", connection_id)
        return f"Disconnected: {connection_id}"

    @mcp.tool(name="serial_send")
    async def serial_send(
        connection_id: str,
        data: str,
    ) -> str:
        """Write data to the serial port. Does not wait for a response.

        Use ``serial_read`` afterwards to read any response from the device.

        Args:
            connection_id: Active serial connection ID.
            data: String data to write (will be UTF-8 encoded).
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        try:
            await conn.send(data.encode("utf-8"))
        except Exception as exc:
            raise ToolError(f"Send failed: {exc}") from exc

        return f"Sent {len(data)} bytes"

    @mcp.tool(name="serial_read")
    async def serial_read(
        connection_id: str,
        timeout_s: float = 5.0,
    ) -> str:
        """Read data from the serial port buffer.

        Returns whatever data is available within the timeout period.
        Call this after ``serial_send`` to read the device response.

        Args:
            connection_id: Active serial connection ID.
            timeout_s: How long to wait for data, in seconds (default 5).
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        try:
            data = await conn.recv(timeout_s)
        except Exception as exc:
            raise ToolError(f"Read failed: {exc}") from exc

        return data.decode("utf-8", errors="replace") or "(no data)"
