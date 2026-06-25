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


def _expand_escapes(s: str) -> str:
    """Decode ``\\xNN`` escape sequences into actual control characters.

    Example: ``"\\x03"`` (4 chars) → ``"\\x03"`` (1 char, Ctrl+C).
    Only ``\\x`` hex escapes are expanded; other backslash sequences are kept
    as-is so paths like ``C:\\Users`` are not corrupted.
    """
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), s)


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

        raw = result.data or ""

        # Strip trailing prompt when matched (the $ anchor keeps it at end)
        if result.matched and raw:
            raw = raw[: result.match_start]

        # Strip echoed command when it appears as the first line
        if raw:
            sent_cmd = _expand_escapes(command)
            idx = raw.find("\n")
            if idx != -1:
                first_line = raw[:idx].rstrip("\r")
                if first_line == sent_cmd:
                    raw = raw[idx + 1 :]

        # Clean up trailing line-ending artifacts
        raw = raw.strip("\r\n")

        return ExecuteResult(
            output=raw,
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

        # Send the command (expand \\xNN escapes for control chars).
        payload = (_expand_escapes(command) + "\n").encode("utf-8")
        ser.write(payload)

        # Read until prompt matched or timeout.
        data = ""
        deadline = time.monotonic() + timeout
        prompt_re = re.compile(prompt_pattern)

        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                ser.timeout = min(remaining, timeout)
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
                        match_start=m.start(),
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
