"""SSH (paramiko) connection implementing ProtocolConnection.

Uses a shared ``ThreadPoolExecutor`` and per-connection ``asyncio.Lock``
for thread safety.  All paramiko operations are offloaded via
``asyncio.to_thread()``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor

import paramiko
from scp import SCPClient

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ExecuteResult,
    ProtocolConnection,
    TransferResult,
)

logger = logging.getLogger(__name__)

# Shared executor across all SSH connections.
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ssh")


class SSHConnection(ProtocolConnection):
    """Paramiko SSH connection with per-connection lock."""

    def __init__(self) -> None:
        self._client: paramiko.SSHClient | None = None
        self._sftp: paramiko.SFTPClient | None = None
        self._timeout = 30.0
        self._lock = asyncio.Lock()

    async def connect(self, config: ConnectionConfig) -> None:
        self._timeout = config.timeout

        def _connect():
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

            # Configure transport with compatible algorithms for dropbear (OpenWrt)
            transport = paramiko.Transport((config.host, config.port))
            transport.local_version = "SSH-2.0-OpenSSH_8.9"

            # Disable algorithms that might not be supported by dropbear
            transport.disabled_algorithms = {
                'pubkeys': ['rsa-sha2-256', 'rsa-sha2-512'],
                'kex': ['ecdh-sha2-nistp256', 'ecdh-sha2-nistp384', 'ecdh-sha2-nistp521'],
            }

            transport.connect(
                username=config.username,
                password=config.password or None,
            )

            client._transport = transport
            client._policy = paramiko.AutoAddPolicy()
            client._host_keys = client._system_host_keys
            client._connected = True

            transport.set_keepalive(30)
            return client

        def _connect_simple():
            """Fallback: simple connect without custom transport config."""
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            client.connect(
                hostname=config.host,
                port=config.port,
                username=config.username,
                password=config.password or None,
                key_filename=config.private_key or None,
                timeout=config.timeout,
                look_for_keys=False,
                allow_agent=False,
            )
            client.get_transport().set_keepalive(30)
            return client

        # Try with compatible transport first, fallback to simple connect
        try:
            self._client = await asyncio.to_thread(_connect)
            logger.info("SSH: connected to %s:%d (compatible mode)", config.host, config.port)
        except Exception as e:
            logger.warning("SSH: compatible connect failed, trying simple mode: %s", e)
            try:
                self._client = await asyncio.to_thread(_connect_simple)
                logger.info("SSH: connected to %s:%d (simple mode)", config.host, config.port)
            except Exception:
                logger.exception("SSH: connection failed to %s:%d", config.host, config.port)
                raise

        # Try to open SFTP, but don't fail if it's not available (e.g., dropbear on OpenWrt)
        try:
            self._sftp = await asyncio.to_thread(self._client.open_sftp)
            logger.info("SSH: SFTP opened for %s:%d", config.host, config.port)
        except Exception as exc:
            logger.warning(
                "SSH: SFTP not available for %s:%d (%s); using SCP fallback",
                config.host,
                config.port,
                exc,
            )
            self._sftp = None

    async def disconnect(self) -> None:
        async with self._lock:
            if self._sftp:
                try:
                    await asyncio.to_thread(self._sftp.close)
                except Exception:
                    pass
                self._sftp = None
            if self._client:
                try:
                    await asyncio.to_thread(self._client.close)
                except Exception:
                    pass
                self._client = None
            logger.info("SSH: disconnected")

    async def execute(self, command: str, timeout: float) -> ExecuteResult:
        async with self._lock:
            self._assert_connected()

            def _exec():
                stdin, stdout, stderr = self._client.exec_command(
                    command, timeout=timeout
                )
                exit_code = stdout.channel.recv_exit_status()
                out = stdout.read().decode("utf-8", errors="replace")
                err = stderr.read().decode("utf-8", errors="replace")
                return out, err, exit_code

            try:
                out, err, exit_code = await asyncio.to_thread(_exec)
            except Exception as exc:
                return ExecuteResult(
                    output=str(exc), exit_code=-1, timed_out=True
                )

            output = out
            if err:
                output += f"\n[stderr]\n{err}"
            return ExecuteResult(
                output=output.strip("\r\n"),
                exit_code=exit_code,
                duration_ms=0.0,
            )

    async def upload(self, local: str, remote: str) -> TransferResult:
        async with self._lock:
            self._assert_connected()
            start = time.monotonic()

            if self._sftp is not None:
                def _put_sftp():
                    self._sftp.put(local, remote)

                try:
                    await asyncio.to_thread(_put_sftp)
                except Exception as exc:
                    raise RuntimeError(f"SFTP upload failed: {exc}") from exc
            else:
                def _put_scp():
                    transport = self._client.get_transport()
                    if transport is None:
                        raise RuntimeError("SSH transport is not available")
                    with SCPClient(
                        transport, socket_timeout=self._timeout
                    ) as scp:
                        scp.put(local, remote_path=remote)

                try:
                    await asyncio.to_thread(_put_scp)
                except Exception as exc:
                    raise RuntimeError(f"SCP upload failed: {exc}") from exc

            duration = (time.monotonic() - start) * 1000
            import os as _os
            size = _os.path.getsize(local)
            return TransferResult(bytes_transferred=size, duration_ms=duration)

    async def download(self, remote: str, local: str) -> TransferResult:
        async with self._lock:
            self._assert_connected()
            start = time.monotonic()

            if self._sftp is not None:
                def _get_sftp():
                    self._sftp.get(remote, local)

                try:
                    await asyncio.to_thread(_get_sftp)
                except Exception as exc:
                    raise RuntimeError(f"SFTP download failed: {exc}") from exc
            else:
                def _get_scp():
                    transport = self._client.get_transport()
                    if transport is None:
                        raise RuntimeError("SSH transport is not available")
                    with SCPClient(
                        transport, socket_timeout=self._timeout
                    ) as scp:
                        scp.get(remote, local_path=local)

                try:
                    await asyncio.to_thread(_get_scp)
                except Exception as exc:
                    raise RuntimeError(f"SCP download failed: {exc}") from exc

            duration = (time.monotonic() - start) * 1000
            import os as _os
            size = _os.path.getsize(local)
            return TransferResult(bytes_transferred=size, duration_ms=duration)

    def _assert_connected(self) -> None:
        if self._client is None:
            raise RuntimeError("SSH: not connected")
