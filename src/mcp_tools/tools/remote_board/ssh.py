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
        self._lock = asyncio.Lock()

    async def connect(self, config: ConnectionConfig) -> None:
        def _connect():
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

        try:
            self._client = await asyncio.to_thread(_connect)
            self._sftp = await asyncio.to_thread(self._client.open_sftp)
            logger.info("SSH: connected to %s:%d", config.host, config.port)
        except Exception:
            logger.exception("SSH: connection failed to %s:%d", config.host, config.port)
            # Close the SSH client if it connected but SFTP failed.
            if self._client:
                try:
                    await asyncio.to_thread(self._client.close)
                except Exception:
                    pass
                self._client = None
            raise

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

            def _put():
                self._sftp.put(local, remote)

            try:
                await asyncio.to_thread(_put)
            except Exception as exc:
                raise RuntimeError(f"SFTP upload failed: {exc}") from exc

            duration = (time.monotonic() - start) * 1000
            import os as _os
            size = _os.path.getsize(local)
            return TransferResult(bytes_transferred=size, duration_ms=duration)

    async def download(self, remote: str, local: str) -> TransferResult:
        async with self._lock:
            self._assert_connected()
            start = time.monotonic()

            def _get():
                self._sftp.get(remote, local)

            try:
                await asyncio.to_thread(_get)
            except Exception as exc:
                raise RuntimeError(f"SFTP download failed: {exc}") from exc

            duration = (time.monotonic() - start) * 1000
            import os as _os
            size = _os.path.getsize(local)
            return TransferResult(bytes_transferred=size, duration_ms=duration)

    def _assert_connected(self) -> None:
        if self._client is None:
            raise RuntimeError("SSH: not connected")
