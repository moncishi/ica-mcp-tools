"""Tests for serial connection — send, recv, connect/disconnect."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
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
async def test_send_writes_bytes(conn, mock_serial):
    """send() writes raw bytes to the serial port."""
    await conn.send(b"test data")
    mock_serial.write.assert_called_once_with(b"test data")


@pytest.mark.asyncio
async def test_send_not_connected():
    """send() raises RuntimeError when not connected."""
    c = SerialConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.send(b"data")


@pytest.mark.asyncio
async def test_recv_collects_data(conn, mock_serial):
    """recv() reads until timeout."""
    mock_serial.read.return_value = b"hello"

    call_count = [0]

    def _monotonic():
        call_count[0] += 1
        if call_count[0] <= 3:
            return 0.0
        return 100.0

    with patch("time.monotonic", side_effect=_monotonic):
        data = await conn.recv(timeout=0.5)
    assert b"hello" in data


@pytest.mark.asyncio
async def test_recv_not_connected():
    """recv() raises RuntimeError when not connected."""
    c = SerialConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.recv(timeout=1.0)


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
async def test_disconnect_not_connected():
    """disconnect is safe when not connected."""
    c = SerialConnection()
    await c.disconnect()
