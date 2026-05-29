"""Serial (pyserial) connection implementing ProtocolConnection."""

from __future__ import annotations

import asyncio
import logging
import re
import time

import serial

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ExecuteResult,
    ProtocolConnection,
    SendExpectResult,
    TransferResult,
)

logger = logging.getLogger(__name__)


class SerialConnection(ProtocolConnection):
    """Serial-port connection via pyserial."""

    def __init__(self) -> None:
        self._ser: serial.Serial | None = None
        self._config: ConnectionConfig | None = None
        self._lock = asyncio.Lock()

    async def connect(self, config: ConnectionConfig) -> None:
        self._config = config
        self._ser = serial.Serial(
            port=config.host or "/dev/ttyUSB0",
            baudrate=config.baudrate,
            timeout=config.timeout,
            write_timeout=config.timeout,
        )
        logger.info(
            "Serial: connected %s @ %d baud",
            self._ser.port,
            self._ser.baudrate,
        )

    async def disconnect(self) -> None:
        async with self._lock:
            if self._ser and self._ser.is_open:
                self._ser.close()
                logger.info("Serial: disconnected")
            self._ser = None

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
        ser = self._ser

        # Flush input buffer.
        ser.reset_input_buffer()

        # Send the command.
        ser.write((command + "\n").encode("utf-8"))

        # Read until prompt matched or timeout.
        data = ""
        deadline = time.monotonic() + timeout
        prompt_re = re.compile(prompt_pattern)

        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            # Non-blocking read up to 4096 bytes.
            try:
                chunk = ser.read(int(remaining * ser.baudrate / 10) or 1)
            except serial.SerialException:
                break
            if chunk:
                decoded = chunk.decode("utf-8", errors="replace")
                data += decoded
                # Check for prompt match at the end of data.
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
        """Upload via serial (chunked base64)."""
        from mcp_tools.tools.remote_board.file_transfer import upload_base64

        async with self._lock:
            self._assert_connected()
            return await upload_base64(self, local, remote)

    async def download(self, remote: str, local: str) -> TransferResult:
        """Download via serial (chunked base64)."""
        from mcp_tools.tools.remote_board.file_transfer import download_base64

        async with self._lock:
            self._assert_connected()
            return await download_base64(self, remote, local)

    async def send(self, data: bytes) -> None:
        self._assert_connected()
        self._ser.write(data)

    async def recv(self, timeout: float) -> bytes:
        self._assert_connected()
        deadline = time.monotonic() + timeout
        buf = bytearray()
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            chunk = self._ser.read(max(1, int(remaining * 115200 / 10)))
            if chunk:
                buf.extend(chunk)
        return bytes(buf)

    def _assert_connected(self) -> None:
        if self._ser is None or not self._ser.is_open:
            raise RuntimeError("Serial: not connected")
