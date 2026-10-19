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
    - ``serial_expect_send``
    - ``serial_read``
"""

from __future__ import annotations

import asyncio
import logging
import os

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mcp_tools.config import get_config
from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ConnectionNotFound,
    find_connection,
    get_connection,
    remove_connection,
    save_connection,
)

logger = logging.getLogger(__name__)


def _serial_conn(connection_id: str = ""):
    """Return the serial connection or raise a ToolError.

    *connection_id* is forgiving: a full id (``serial://COM20:115200``), just
    the port (``COM20``), or empty when only one serial session is open.
    """
    from mcp_tools.tools.remote_board.serial import SerialConnection

    try:
        cid, conn = find_connection(connection_id, protocol="serial")
    except ConnectionNotFound as exc:
        hint = f" (candidates: {', '.join(exc.candidates)})" if exc.candidates else ""
        raise ToolError(f"{exc}{hint}") from exc
    if not isinstance(conn, SerialConnection):
        raise ToolError(f"Not a serial connection: {cid}")
    return conn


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

        remove_connection(connection_id)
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

    @mcp.tool(name="serial_status")
    async def serial_status(port: str) -> dict:
        """Probe whether a serial port exists and whether it is currently in use.

        Note: the in-use check opens the port briefly, which toggles DTR/RTS.
        Some boards reset on that signal, so avoid calling this on a device
        whose state matters while a session is meant to stay untouched.
        """
        import serial

        ports = [
            getattr(item, "device", str(item))
            for item in serial.tools.list_ports.comports()
        ]
        normalized = os.path.normcase(port)
        exists = any(os.path.normcase(p) == normalized for p in ports)

        if not exists:
            return {"port": port, "exists": False, "in_use": False, "error": "port not found"}

        error = ""
        in_use = False
        try:
            ser = serial.Serial(port, timeout=1)
            try:
                ser.close()
            except Exception:
                pass
        except PermissionError as exc:
            in_use = True
            error = str(exc)
        except FileNotFoundError as exc:
            exists = False
            in_use = False
            error = str(exc)
        except OSError as exc:
            in_use = True
            error = str(exc)
        except Exception as exc:
            error = str(exc)

        return {"port": port, "exists": exists, "in_use": in_use, "error": error}

    @mcp.tool(name="serial_connect")
    async def serial_connect(
        port: str,
        baudrate: int = 0,
        capture_file: str = "",
    ) -> str:
        """Open a serial port session (reader + drop monitor start here).

        Args:
            port: Serial port device path (e.g. ``COM3``, ``/dev/ttyUSB0``).
            baudrate: Baud rate; ``0`` uses the server default
                (``serial_default_baud``, 115200).
            capture_file: Optional file that receives the full raw RX stream.
                Must live inside the server work dir (``work_dir``); relative
                names such as ``logs/flash.log`` are resolved against it.
                The file is **appended** to, so reconnecting with the same
                path continues the same timeline (it also survives a
                ``serial_set_baud`` change without losing anything).

        Returns:
            ``"Connected: serial://{port}"``.  Reconnecting without
            ``capture_file`` appends a warning, because RX capture silently
            stops in that case.  Use ``serial_set_baud`` instead of
            disconnect/reconnect when only the baud rate changes.
        """
        from mcp_tools.tools.remote_board.serial import SerialConnection

        cfg = get_config()
        baud = baudrate or cfg.serial_default_baud

        if capture_file:
            try:
                capture_file = str(cfg.resolve_in_work_dir(capture_file))
            except ValueError as exc:
                raise ToolError(str(exc)) from exc

        # Windows gives out one handle per port: reconnecting (even at a
        # different baud rate) must first close the old session, otherwise
        # opening the port fails with PermissionError.
        note = ""
        try:
            old_cid, old_conn = find_connection(port, protocol="serial")
        except ConnectionNotFound:
            old_cid, old_conn = "", None
        if old_conn is not None:
            old_capture = (
                getattr(getattr(old_conn, "_config", None), "capture_file", "") or ""
            )
            try:
                await old_conn.disconnect()
            finally:
                remove_connection(old_cid)
            if not capture_file and old_capture:
                note = (
                    f"\nWarning: capture_file not set - RX capture stopped"
                    f" (was {old_capture}); pass the same path to continue it."
                )

        config = ConnectionConfig(
            protocol="serial",
            host=port,
            baudrate=baud,
            capture_file=capture_file,
            extra={"rx_max_bytes": cfg.serial_rx_max_mb * 1024 * 1024},
        )

        conn = SerialConnection()
        try:
            await conn.connect(config)
        except Exception as exc:
            raise ToolError(f"Serial connection failed: {exc}") from exc

        cid = f"serial://{port}"
        save_connection(cid, conn)
        logger.info("Serial connected: %s", cid)
        return f"Connected: {cid}{note}"

    @mcp.tool(name="serial_disconnect")
    async def serial_disconnect(connection_id: str = "") -> str:
        """Close a serial port connection.

        Args:
            connection_id: Connection ID (``serial://COM20``), just the port
                (``COM20``), or empty when only one serial session is open.
        """
        try:
            cid, conn = find_connection(connection_id, protocol="serial")
        except ConnectionNotFound as exc:
            hint = f" (candidates: {', '.join(exc.candidates)})" if exc.candidates else ""
            raise ToolError(f"{exc}{hint}") from exc

        try:
            await conn.disconnect()
        except Exception as exc:
            raise ToolError(f"Disconnect failed: {exc}") from exc

        remove_connection(cid)
        logger.info("Serial disconnected: %s", cid)
        return f"Disconnected: {cid}"

    @mcp.tool(name="serial_send")
    async def serial_send(
        connection_id: str = "",
        data: str = "",
    ) -> str:
        """Write data to the serial port. Does not wait for a response.

        Use ``serial_read`` afterwards to read any response from the device.

        Args:
            connection_id: Connection ID (``serial://COM20``), just the port
                (``COM20``), or empty when only one serial session is open.
            data: Text to write; ``\\xNN`` escapes are expanded
                (e.g. ``"\\x03"`` sends Ctrl+C).
        """
        conn = _serial_conn(connection_id)

        try:
            # conn._lock serializes port access: concurrent MCP calls must
            # not interleave expect/send/read sequences on one serial port.
            async with conn._lock:
                written = await asyncio.to_thread(conn.send_text, data)
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            raise ToolError(f"Send failed: {exc}") from exc

        return f"Sent {written} bytes"

    @mcp.tool(name="serial_expect_send")
    async def serial_expect_send(
        connection_id: str = "",
        pre_pattern: str = "",
        send_data: str = "",
        post_pattern: str = "",
        timeout_s: float = 10.0,
        legacy_match: bool = False,
    ) -> dict:
        """Wait for a prompt, send a command, wait for its response — one call.

        This is the U-Boot interaction primitive: every step of a flashing
        script is "expect → send → expect".  Old output is consumed line by
        line while waiting, so a chatty device cannot stall the session.

        Args:
            connection_id: Connection ID (``serial://COM20``), just the port
                (``COM20``), or empty when only one serial session is open.
            pre_pattern: Text (or ``re:<regex>``) to wait for *before* sending.
                Empty = send immediately.  A pre-timeout skips the send.
            send_data: Payload to write; ``\\xNN`` escapes are expanded.
                Empty = wait only.
            post_pattern: Text (or ``re:<regex>``) to wait for after sending.
                Empty = nothing to wait for.
            timeout_s: Timeout applied to each wait phase.
            legacy_match: ``True`` restores the old whole-buffer post
                matching (stale backlog and command echo can satisfy
                ``post_pattern``).  Default ``False``: the post phase only
                sees data arriving *after* the send, with echoed command
                lines absorbed first — so ``post_matched: true`` really
                means the device produced the pattern after your command.

        Returns:
            ``{"pre_matched", "post_matched", "matched_text", "timed_out",
            "ignored_stale_bytes", "ignored_echo_bytes",
            "matched_after_send"}``.
            Untaken phases report ``True``; ``timed_out`` only turns ``True``
            when a requested pattern never appeared.  ``matched_after_send``
            is ``True`` only when ``post_pattern`` was satisfied by data
            produced after the send.
        """
        conn = _serial_conn(connection_id)

        try:
            async with conn._lock:
                return await asyncio.to_thread(
                    conn.expect_send,
                    pre_pattern,
                    send_data,
                    post_pattern,
                    timeout_s,
                    legacy_match,
                )
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            raise ToolError(f"Expect/send failed: {exc}") from exc

    @mcp.tool(name="serial_read")
    async def serial_read(
        connection_id: str = "",
        timeout_s: float = 5.0,
    ) -> str:
        """Take everything the device has sent so far (buffer is cleared).

        The reader thread collects output continuously (also into
        ``capture_file``), so this call returns the backlog accumulated since
        the previous read and empties the buffer.

        Args:
            connection_id: Connection ID (``serial://COM20``), just the port
                (``COM20``), or empty when only one serial session is open.
            timeout_s: How long to wait for new data, in seconds (default 5).
        """
        conn = _serial_conn(connection_id)

        try:
            async with conn._lock:
                data = await asyncio.to_thread(conn.read_all, timeout_s)
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            raise ToolError(f"Read failed: {exc}") from exc

        return data.decode("utf-8", errors="replace") or "(no data)"

    @mcp.tool(name="serial_set_baud")
    async def serial_set_baud(
        connection_id: str = "",
        baudrate: int = 0,
    ) -> str:
        """Change the baud rate of an open serial session — no reconnect.

        Preferred over disconnect+reconnect when only the speed changes: the
        session and its ``capture_file`` handle keep running, so the capture
        timeline has no gap and ``connection_id`` stays valid.

        Args:
            connection_id: Connection ID (``serial://COM20``), just the port
                (``COM20``), or empty when only one serial session is open.
            baudrate: New baud rate (positive integer, e.g. 921600).
        """
        conn = _serial_conn(connection_id)

        if baudrate <= 0:
            raise ToolError("baudrate must be a positive integer")

        try:
            async with conn._lock:
                await asyncio.to_thread(conn.set_baud, baudrate)
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            raise ToolError(f"Baud change failed: {exc}") from exc

        return f"Baudrate set: {baudrate}"
