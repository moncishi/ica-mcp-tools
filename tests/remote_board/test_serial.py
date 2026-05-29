"""Tests for serial connection — prompt matching, timeout, SendExpectResult."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ExecuteResult,
    SendExpectResult,
)
from mcp_tools.tools.remote_board.serial import SerialConnection


@pytest.fixture
def mock_serial() -> MagicMock:
    ser = MagicMock()
    ser.is_open = True
    ser.port = "/dev/ttyUSB0"
    ser.baudrate = 115200
    return ser


@pytest.fixture
def conn(mock_serial) -> SerialConnection:
    c = SerialConnection()
    c._ser = mock_serial
    c._config = ConnectionConfig(
        protocol="serial", host="/dev/ttyUSB0", timeout=30.0
    )
    return c


@pytest.mark.asyncio
async def test_send_expect_matched(conn, mock_serial):
    """Prompt pattern matches and returns collected data."""
    mock_serial.reset_input_buffer = MagicMock()
    mock_serial.write = MagicMock()
    # Simulate receiving data with prompt.
    mock_serial.read.side_effect = [
        b"hello\r\n",
        b"user@board:~$ ",
        b"",  # end reads
    ]

    result = await conn.execute("echo hello", timeout=10.0)
    assert isinstance(result, ExecuteResult)
    assert result.timed_out is False
    assert "hello" in result.output


@pytest.mark.asyncio
async def test_send_expect_timeout(conn, mock_serial):
    """Timeout returns partial data with timed_out=True."""
    mock_serial.reset_input_buffer = MagicMock()
    mock_serial.write = MagicMock()
    mock_serial.read.return_value = b"partial output "

    result = await conn.execute("slow-cmd", timeout=0.5)
    assert result.timed_out is True
    assert "partial output" in result.output


@pytest.mark.asyncio
async def test_execute_not_connected():
    """Calling execute without connect raises RuntimeError."""
    conn = SerialConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await conn.execute("ls", timeout=10.0)


@pytest.mark.asyncio
async def test_connect_and_disconnect():
    """connect() opens port, disconnect() closes it."""
    ser = MagicMock()
    ser.is_open = True

    conn = SerialConnection()
    with patch("serial.Serial", return_value=ser):
        await conn.connect(
            ConnectionConfig(protocol="serial", host="COM3", baudrate=9600)
        )
        assert conn._ser is not None

    await conn.disconnect()
    assert conn._ser is None


@pytest.mark.asyncio
async def test_upload_download_delegates(conn, mock_serial):
    """upload/download delegate to file_transfer."""
    mock_serial.reset_input_buffer = MagicMock()
    mock_serial.write = MagicMock()
    mock_serial.read.return_value = b"done\r\n$ "

    with patch(
        "mcp_tools.tools.remote_board.file_transfer.upload_base64",
        return_value=AsyncMock(),
    ) as mock_up:
        mock_up.return_value.bytes_transferred = 42
        mock_up.return_value.duration_ms = 10.0
        result = await conn.upload("/local/path", "/remote/path")
        assert result.bytes_transferred == 42
