"""Telnet (telnetlib3) connection implementing ProtocolConnection."""

from __future__ import annotations

import asyncio
import logging
import re
import time

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ExecuteResult,
    ProtocolConnection,
    SendExpectResult,
    TransferResult,
)

logger = logging.getLogger(__name__)


class TelnetConnection(ProtocolConnection):
    """Telnet connection via telnetlib3."""

    def __init__(self) -> None:
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._config: ConnectionConfig | None = None
        self._lock = asyncio.Lock()

    async def connect(self, config: ConnectionConfig) -> None:
        self._config = config
        try:
            import telnetlib3

            self._reader, self._writer = await telnetlib3.open_connection(
                host=config.host,
                port=config.port,
            )
            logger.info("Telnet: connected to %s:%d", config.host, config.port)
        except Exception:
            logger.exception(
                "Telnet: connection failed to %s:%d", config.host, config.port
            )
            raise

    async def disconnect(self) -> None:
        async with self._lock:
            if self._writer:
                self._writer.close()
                self._writer = None
                self._reader = None
                logger.info("Telnet: disconnected")

    async def execute(self, command: str, timeout: float) -> ExecuteResult:
        async with self._lock:
            self._assert_connected()
            pattern = self._config.prompt_pattern if self._config else r".*[#$>]\s*$"
            result = await self._send_expect(command, pattern, timeout)
        return ExecuteResult(
            output=result.data or "",
            timed_out=result.timed_out,
            duration_ms=0.0,
        )

    async def _send_expect(
        self,
        command: str,
        prompt_pattern: str,
        timeout: float,
    ) -> SendExpectResult:
        """Send *command*, wait for prompt match, return collected data."""
        self._assert_connected()
        writer = self._writer
        reader = self._reader

        writer.write((command + "\n").encode("utf-8"))

        data = ""
        deadline = time.monotonic() + timeout
        prompt_re = re.compile(prompt_pattern)

        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                chunk = await asyncio.wait_for(reader.read(4096), timeout=max(0.1, remaining))
            except (asyncio.TimeoutError, ConnectionError):
                break
            if chunk:
                data += chunk
                m = prompt_re.search(data)
                if m:
                    return SendExpectResult(
                        data=data,
                        matched=True,
                        timed_out=False,
                        match_position=m.end(),
                    )

        return SendExpectResult(
            data=data,
            matched=False,
            timed_out=True,
        )

    async def upload(self, local: str, remote: str) -> TransferResult:
        from mcp_tools.tools.remote_board.file_transfer import upload_base64

        async with self._lock:
            self._assert_connected()
            return await upload_base64(self, local, remote)

    async def download(self, remote: str, local: str) -> TransferResult:
        from mcp_tools.tools.remote_board.file_transfer import download_base64

        async with self._lock:
            self._assert_connected()
            return await download_base64(self, remote, local)

    def _assert_connected(self) -> None:
        if self._writer is None:
            raise RuntimeError("Telnet: not connected")
