"""Remote board MCP tools — protocol-specific tools for SSH and Serial.

Tools:
  Host:
    - ``host_status``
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
    - ``serial_execute``
    - ``serial_send``
    - ``serial_expect_send``
    - ``serial_read``
    - ``serial_set_baud``
    - ``serial_status``
"""

from __future__ import annotations

import asyncio
import logging
import os
import time

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mcp_tools.config import get_config
from mcp_tools.shared.network import get_network_info
from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ConnectionNotFound,
    find_connection,
    get_connection,
    list_connections,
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


async def _run_serial_op(
    conn, fn, *args, lock_timeout: float | None = None
):
    """Run a blocking serial operation safely under ``conn._lock``.

    - If *lock_timeout* is set and ``conn._lock`` is busy longer than that,
      raises ``ToolError("Serial port busy ...")`` instead of blocking blindly.
    - If cancelled (client timeout/disconnect), signals ``conn._op_cancel`` and
      briefly awaits worker thread teardown before releasing ``conn._lock`` so
      two threads never write or drain ``_rx_buffer`` concurrently.
    """
    acquired = False
    try:
        if lock_timeout is not None:
            try:
                await asyncio.wait_for(conn._lock.acquire(), timeout=lock_timeout)
            except asyncio.TimeoutError:
                raise ToolError(
                    "Serial port busy: another operation holds the port"
                ) from None
        else:
            await conn._lock.acquire()
        acquired = True
        conn._op_cancel.clear()
        task = asyncio.ensure_future(
            asyncio.to_thread(conn._run_with_op_lock, fn, *args)
        )
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            conn._op_cancel.set()
            try:
                await asyncio.wait_for(task, timeout=1.0)
            except (asyncio.TimeoutError, Exception):
                pass
            raise
    finally:
        if acquired:
            conn._lock.release()


def register(mcp: FastMCP) -> None:
    """Register remote board tools on the FastMCP instance."""

    # ------------------------------------------------------------------ #
    #  Environment discovery
    # ------------------------------------------------------------------ #

    @mcp.tool(name="host_status")
    async def host_status(target_host: str = "") -> dict:
        """Discover serial ports, active sessions, network IPs and staging_dir.

        Never opens any serial port handle (zero DTR/RTS reset risk).
        Optionally probes outbound route IP toward *target_host* via UDP.
        """
        import serial.tools.list_ports

        cfg = get_config()
        active_cids = list_connections()
        serial_by_port: dict[str, str] = {}
        for cid in active_cids:
            if cid.startswith("serial://"):
                conn = get_connection(cid)
                host = getattr(getattr(conn, "_config", None), "host", "")
                if host:
                    serial_by_port[os.path.normcase(host)] = cid

        poe_by_serial: dict[str, dict] = {}
        poe_mappings = (
            list(getattr(cfg, "poe_ports", []) or [])
            if getattr(cfg, "poe_enabled", False)
            else []
        )
        for item in poe_mappings:
            if isinstance(item, dict) and item.get("serial"):
                poe_by_serial[os.path.normcase(str(item["serial"]).strip())] = item

        ports = []
        for item in await asyncio.to_thread(serial.tools.list_ports.comports):
            dev = getattr(item, "device", str(item))
            cid = serial_by_port.get(os.path.normcase(dev))
            entry = {
                "port": dev,
                "description": getattr(item, "description", "") or "",
                "hwid": getattr(item, "hwid", "") or "",
                "connected": cid is not None,
                "connection_id": cid,
            }
            mapped = poe_by_serial.get(os.path.normcase(dev))
            if mapped is not None:
                entry["poe_port"] = mapped.get("port")
                if mapped.get("ip"):
                    entry["board_ip"] = mapped["ip"]
            ports.append(entry)

        network = await asyncio.to_thread(get_network_info, target_host)
        poe_info = (
            {
                "enabled": True,
                "host": getattr(cfg, "poe_host", ""),
                "ports": poe_mappings,
            }
            if getattr(cfg, "poe_enabled", False)
            else {"enabled": False}
        )
        return {
            "serial_ports": ports,
            "connections": active_cids,
            "network": network,
            "project_dir": getattr(cfg, "project_dir", ""),
            "staging_dir": cfg.staging_dir,
            "poe": poe_info,
        }

    # ------------------------------------------------------------------ #
    #  SSH tools
    # ------------------------------------------------------------------ #

    @mcp.tool(name="ssh_connect")
    async def ssh_connect(
        host: str,
        port: int = 22,
        username: str = "",
        password: str = "",
        private_key: str = "",
        timeout: float = 30.0,
    ) -> str:
        """Open an SSH connection to a remote board.

        Args:
            host: Hostname or IP address.
            port: SSH port (default 22).
            username: Login username.
            password: Login password (leave empty for passwordless devices such as OpenWrt/Dropbear root without password).
            private_key: Optional path to private key file on the server host.
            timeout: Connection timeout in seconds.
        """
        from mcp_tools.tools.remote_board.ssh import SSHConnection

        cid = f"ssh://{host}:{port}"
        old_conn = get_connection(cid)
        if old_conn is not None:
            try:
                await old_conn.disconnect()
            finally:
                remove_connection(cid)

        config = ConnectionConfig(
            protocol="ssh",
            host=host,
            port=port,
            username=username,
            password=password,
            private_key=private_key,
            timeout=timeout,
        )

        conn = SSHConnection()
        try:
            await conn.connect(config)
        except Exception as exc:
            raise ToolError(f"SSH connection failed: {exc}") from exc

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
        finally:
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
        if getattr(conn, "is_transport_dead", lambda: False)():
            remove_connection(connection_id)
            raise ToolError(f"SSH connection lost: {connection_id}")

        try:
            result = await conn.execute(command, timeout_s)
        except Exception as exc:
            if getattr(conn, "connection_lost", False):
                remove_connection(connection_id)
            raise ToolError(f"Execution failed: {exc}") from exc

        if getattr(conn, "connection_lost", False):
            remove_connection(connection_id)
            raise ToolError(f"SSH connection lost: {result.output}")

        output = result.output.strip("\r\n")
        if result.timed_out:
            output += f"\n[Timed out after {timeout_s}s]"
        if result.exit_code is not None:
            output += f"\n[exit_code={result.exit_code}]"
        return output or "(empty output)"

    @mcp.tool(name="ssh_shell_open")
    async def ssh_shell_open(
        connection_id: str,
        term: str = "vt100",
        width: int = 160,
        height: int = 48,
        wait_s: float = 1.0,
    ) -> dict:
        """Open a persistent interactive PTY shell on an SSH connection.

        Preserves working directory (``cd``), environment variables (``export``),
        and interactive CLI state across ``ssh_shell_exec`` calls until closed.
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")
        try:
            res = await conn.shell_open(term=term, width=width, height=height, wait_s=wait_s)
        except Exception as exc:
            if getattr(conn, "is_transport_dead", lambda: False)():
                remove_connection(connection_id)
            raise ToolError(f"SSH shell open failed: {exc}") from exc
        return {"connection_id": connection_id, **res}

    @mcp.tool(name="ssh_shell_exec")
    async def ssh_shell_exec(
        connection_id: str,
        command: str,
        prompt_pattern: str = "",
        timeout_s: float = 30.0,
    ) -> dict:
        """Execute a command inside the open persistent PTY shell."""
        if not command:
            raise ToolError("command must be non-empty")
        if timeout_s <= 0:
            raise ToolError("timeout_s must be positive")
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")
        try:
            return await conn.shell_exec(
                command, prompt_pattern=prompt_pattern, timeout_s=timeout_s
            )
        except Exception as exc:
            if getattr(conn, "is_transport_dead", lambda: False)():
                remove_connection(connection_id)
            raise ToolError(f"SSH shell exec failed: {exc}") from exc

    @mcp.tool(name="ssh_shell_send")
    async def ssh_shell_send(
        connection_id: str,
        data: str = "",
        read_timeout_s: float = 0.5,
    ) -> dict:
        """Send raw input (e.g. ``\\x03`` or interactive prompt reply) to PTY shell."""
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")
        try:
            return await conn.shell_send(data, read_timeout_s=read_timeout_s)
        except Exception as exc:
            if getattr(conn, "is_transport_dead", lambda: False)():
                remove_connection(connection_id)
            raise ToolError(f"SSH shell send failed: {exc}") from exc

    @mcp.tool(name="ssh_shell_close")
    async def ssh_shell_close(connection_id: str) -> str:
        """Close the persistent PTY shell channel on *connection_id*."""
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")
        try:
            await conn.shell_close()
        except Exception as exc:
            raise ToolError(f"SSH shell close failed: {exc}") from exc
        return f"Shell closed: {connection_id}"

    @mcp.tool(name="ssh_upload")
    async def ssh_upload(
        connection_id: str,
        local_path: str,
        remote_path: str,
    ) -> str:
        """Upload a file from ``staging_dir`` on the MCP server host.

        Uses SFTP with runtime SCP fallback. ``local_path`` must live inside
        ``config.staging_dir`` (relative names resolve against it).
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        cfg = get_config()
        try:
            safe_local = cfg.resolve_in_staging_dir(local_path)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

        try:
            result = await conn.upload(str(safe_local), remote_path)
        except Exception as exc:
            if getattr(conn, "connection_lost", False):
                remove_connection(connection_id)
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
        """Download a remote file to an exact path inside ``staging_dir``.

        Uses SFTP with runtime SCP fallback. ``local_path`` must live inside
        ``config.staging_dir``; missing parent directories are created automatically.
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        cfg = get_config()
        try:
            safe_local = cfg.resolve_in_staging_dir(local_path)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

        try:
            safe_local.parent.mkdir(parents=True, exist_ok=True)
            result = await conn.download(remote_path, str(safe_local))
        except Exception as exc:
            if getattr(conn, "connection_lost", False):
                remove_connection(connection_id)
            raise ToolError(f"Download failed: {exc}") from exc

        return (
            f"Downloaded {result.bytes_transferred} bytes "
            f"in {result.duration_ms:.0f} ms"
        )

    @mcp.tool(name="ssh_relay_upload")
    async def ssh_relay_upload(
        connection_id: str,
        source_path: str,
        remote_path: str,
        source_host: str = "",
        source_username: str = "",
        source_password: str = "",
        source_port: int = 0,
        timeout_s: float = 60.0,
    ) -> dict:
        """Relay a file from an Ubuntu SSH host to the connected ARM target.

        ``source_host``, ``source_username`` and ``source_port`` default to
        ``config.server_host`` / ``config.server_user`` / ``config.server_port``
        when omitted.  Uses ``config.server_key_path`` if no password is passed.
        """
        conn = get_connection(connection_id)
        if conn is None:
            raise ToolError(f"No active connection: {connection_id}")

        cfg = get_config()
        resolved_host = source_host or cfg.server_host
        resolved_user = source_username or cfg.server_user
        resolved_port = source_port if source_port > 0 else cfg.server_port
        key_path = cfg.server_key_path if not source_password else ""

        if not resolved_host:
            raise ToolError(
                "source_host is not configured: pass it explicitly or set "
                "server_host in config/mcp-server.config.json"
            )
        if not resolved_user:
            raise ToolError(
                "source_username is not configured: pass it explicitly or set "
                "server_user in config/mcp-server.config.json"
            )

        from mcp_tools.tools.remote_board.relay import relay_upload

        try:
            kwargs: dict = {
                "source_host": resolved_host,
                "source_port": resolved_port,
                "source_username": resolved_user,
                "source_password": source_password,
                "source_path": source_path,
                "target_path": remote_path,
                "timeout": timeout_s,
            }
            if key_path:
                kwargs["source_key_path"] = key_path
            return await relay_upload(conn, **kwargs)
        except Exception as exc:
            raise ToolError(f"SSH relay upload failed: {exc}") from exc

    # ------------------------------------------------------------------ #
    #  Serial tools
    # ------------------------------------------------------------------ #

    @mcp.tool(name="serial_status")
    async def serial_status(port: str) -> dict:
        """Inspect a serial port using OS enumeration and active registry only.

        Never opens ``serial.Serial(port)``, preventing accidental DTR/RTS board
        resets.
        """
        import serial.tools.list_ports

        items = await asyncio.to_thread(serial.tools.list_ports.comports)
        normalized = os.path.normcase(port)
        matched_item = next(
            (
                item
                for item in items
                if os.path.normcase(getattr(item, "device", str(item))) == normalized
            ),
            None,
        )
        exists = matched_item is not None
        description = (getattr(matched_item, "description", "") or "") if matched_item else ""
        hwid = (getattr(matched_item, "hwid", "") or "") if matched_item else ""

        try:
            cid, conn = find_connection(port, protocol="serial")
        except ConnectionNotFound:
            cid, conn = None, None

        if conn is not None:
            return {
                "port": port,
                "exists": True,
                "in_use": True,
                "connected": True,
                "connection_id": cid,
                "reconnecting": bool(getattr(conn, "reconnecting", False)),
                "baudrate": getattr(getattr(conn, "_config", None), "baudrate", None),
                "description": description,
                "hwid": hwid,
                "error": "",
            }

        return {
            "port": port,
            "exists": exists,
            "in_use": False,
            "connected": False,
            "connection_id": None,
            "reconnecting": False,
            "baudrate": None,
            "description": description,
            "hwid": hwid,
            "error": "" if exists else "port not found",
        }

    @mcp.tool(name="serial_connect")
    async def serial_connect(
        port: str,
        baudrate: int = 0,
        capture_file: str = "",
        line_ending: str = "\n",
        dtr: bool | None = None,
        rts: bool | None = None,
        reconnect_grace_s: float = 0.0,
        prompt_pattern: str = "",
    ) -> str:
        """Open a serial port session (reader + drop monitor start here).

        Args:
            port: Serial port device path (e.g. ``COM3``, ``/dev/ttyUSB0``).
            baudrate: Baud rate; ``0`` uses ``serial_default_baud`` (115200).
            capture_file: Optional file inside ``staging_dir`` that appends the
                full raw RX stream.
            line_ending: Terminator appended by ``serial_execute`` (or
                ``serial_expect_send(..., append_line_ending=True)``):
                ``"\\n"`` (default), ``"\\r"`` or ``"\\r\\n"``.
            dtr: Optional DTR pin level applied *before* ``open()`` (``None``
                leaves driver default).
            rts: Optional RTS pin level applied *before* ``open()`` (``None``
                leaves driver default).
            reconnect_grace_s: Optional grace window (seconds) to attempt
                transparent same-port reopen on USB-UART reboot re-enumeration.
            prompt_pattern: Optional regex (or ``re:<expr>``) used by
                ``serial_execute`` to detect the shell prompt (empty = default
                ``.*[#$>]\\s*$``).
        """
        from mcp_tools.tools.remote_board.serial import SerialConnection

        if reconnect_grace_s < 0:
            raise ToolError("reconnect_grace_s must be >= 0")

        cfg = get_config()
        baud = baudrate or cfg.serial_default_baud

        if capture_file:
            try:
                capture_file = str(cfg.resolve_in_staging_dir(capture_file))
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
            line_ending=line_ending or "\n",
            prompt_pattern=prompt_pattern or r".*[#$>]\s*$",
            extra={
                "rx_max_bytes": cfg.serial_rx_max_mb * 1024 * 1024,
                "dtr": dtr,
                "rts": rts,
                "reconnect_grace_s": reconnect_grace_s,
            },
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
        timeout_s: float | None = None,
    ) -> str:
        """Write data to the serial port. Does not wait for a response.

        Use ``serial_read`` afterwards to read any response from the device.

        Args:
            connection_id: Connection ID (``serial://COM20``), just the port
                (``COM20``), or empty when only one serial session is open.
            data: Text to write; ``\\xNN`` escapes are expanded
                (e.g. ``"\\x03"`` sends Ctrl+C).
            timeout_s: Optional lock-wait + write timeout in seconds.
        """
        if timeout_s is not None and timeout_s <= 0:
            raise ToolError("timeout_s must be positive")
        conn = _serial_conn(connection_id)

        try:
            written = await _run_serial_op(
                conn,
                conn.send_text,
                data,
                timeout_s,
                lock_timeout=timeout_s,
            )
        except ToolError:
            raise
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            raise ToolError(f"Send failed: {exc}") from exc

        return f"Sent {written} bytes"

    @mcp.tool(name="serial_expect_send")
    async def serial_expect_send(
        connection_id: str = "",
        pre_pattern: str | list[str] = "",
        send_data: str = "",
        post_pattern: str | list[str] = "",
        timeout_s: float = 10.0,
        legacy_match: bool = False,
        append_line_ending: bool = False,
    ) -> dict:
        """Wait for a prompt, send a command, wait for its response — one call.

        This is the U-Boot interaction primitive: every step of a flashing
        script is "expect → send → expect".  Old output is consumed while
        waiting, and post-phase output (tail-bounded to 64 KB) is returned in
        ``output`` even on timeout.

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
            legacy_match: ``True`` restores old whole-buffer post matching.
            append_line_ending: Append configured ``line_ending`` if
                ``send_data`` does not already end with CR or LF (default False).
        """
        conn = _serial_conn(connection_id)

        try:
            return await _run_serial_op(
                conn,
                conn.expect_send,
                pre_pattern,
                send_data,
                post_pattern,
                timeout_s,
                legacy_match,
                append_line_ending,
            )
        except ToolError:
            raise
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            raise ToolError(f"Expect/send failed: {exc}") from exc

    @mcp.tool(name="serial_execute")
    async def serial_execute(
        connection_id: str = "",
        command: str = "",
        timeout_s: float = 30.0,
        prompt_pattern: str = "",
        strip_ansi: bool = True,
    ) -> dict:
        """Run a command over an active serial shell session and wait for prompt.

        Flushes stale pre-send RX bytes, appends the connection's configured
        ``line_ending``, strips the echoed command line, ANSI escape codes (when
        ``strip_ansi=True``), and trailing prompt, and returns ``output`` +
        ``timed_out``.
        """
        if not command:
            raise ToolError("command must be non-empty")
        if timeout_s <= 0:
            raise ToolError("timeout_s must be positive")
        conn = _serial_conn(connection_id)

        try:
            res = await conn.execute(
                command,
                timeout_s,
                prompt_pattern=prompt_pattern,
                strip_ansi=strip_ansi,
            )
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            raise ToolError(f"Serial execute failed: {exc}") from exc

        return {
            "output": res.output,
            "timed_out": res.timed_out,
            "duration_ms": res.duration_ms,
        }

    @mcp.tool(name="serial_read")
    async def serial_read(
        connection_id: str = "",
        timeout_s: float = 5.0,
        idle_timeout_s: float = 0.05,
        peek: bool = False,
    ) -> str:
        """Read buffered data from the serial port.

        ``timeout_s`` covers both waiting to acquire the port lock and waiting
        for new bytes (raises ``Serial port busy`` if another operation keeps
        the lock beyond ``timeout_s``).

        Args:
            connection_id: Connection ID (``serial://COM20``), just the port
                (``COM20``), or empty when only one serial session is open.
            timeout_s: Overall timeout in seconds (default 5).
            idle_timeout_s: Quiet window (seconds) after the first byte arrives
                to coalesce a burst into one read (default 0.05; 0 = return
                immediately on first chunk).
            peek: When ``True``, inspect the RX buffer without clearing it so
                subsequent ``serial_expect_send`` calls can still match prompts.
        """
        if timeout_s <= 0:
            raise ToolError("timeout_s must be positive")
        if idle_timeout_s < 0:
            raise ToolError("idle_timeout_s must be >= 0")
        conn = _serial_conn(connection_id)

        started = time.monotonic()
        try:
            async def _read_budgeted():
                # Acquire lock within overall timeout_s, then spend remainder reading.
                acquired = False
                try:
                    try:
                        await asyncio.wait_for(conn._lock.acquire(), timeout=timeout_s)
                    except asyncio.TimeoutError:
                        raise ToolError(
                            "Serial port busy: another operation holds the port"
                        ) from None
                    acquired = True
                    remaining = max(0.05, timeout_s - (time.monotonic() - started))
                    conn._op_cancel.clear()
                    task = asyncio.ensure_future(
                        asyncio.to_thread(
                            conn._run_with_op_lock,
                            conn.read_all,
                            remaining,
                            idle_timeout_s,
                            peek,
                        )
                    )
                    try:
                        return await asyncio.shield(task)
                    except asyncio.CancelledError:
                        conn._op_cancel.set()
                        conn._notify_rx()
                        try:
                            await asyncio.wait_for(task, timeout=1.0)
                        except (asyncio.TimeoutError, Exception):
                            pass
                        raise
                finally:
                    if acquired:
                        conn._lock.release()

            data = await _read_budgeted()
        except ToolError:
            raise
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            raise ToolError(f"Read failed: {exc}") from exc

        # Normalise CR / CRLF to LF: embedded consoles often end lines with
        # a bare CR, which would otherwise collapse the capture into one line.
        text = data.decode("utf-8", errors="replace")
        return text.replace("\r\n", "\n").replace("\r", "\n") or "(no data)"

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
            await _run_serial_op(conn, conn.set_baud, baudrate, lock_timeout=5.0)
        except ToolError:
            raise
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            raise ToolError(f"Baud change failed: {exc}") from exc

        return f"Baudrate set: {baudrate}"
