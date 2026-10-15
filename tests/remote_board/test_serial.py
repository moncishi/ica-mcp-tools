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
async def test_recv_collects_data(conn):
    """recv() returns what the reader thread has buffered, then clears it."""
    conn._rx_buffer.extend(b"hello")

    data = await conn.recv(timeout=0.5)
    assert data == b"hello"
    # take-and-clear: a second read finds an empty buffer
    assert await conn.recv(timeout=0.05) == b""


@pytest.mark.asyncio
async def test_recv_not_connected():
    """recv() raises RuntimeError when not connected."""
    c = SerialConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.recv(timeout=1.0)


@pytest.mark.asyncio
async def test_serial_status_detects_free_port(monkeypatch):
    """serial_status reports an available port as not in_use."""
    from fastmcp import FastMCP
    from mcp_tools.tools.remote_board import register as register_remote_board

    app = FastMCP("serial-status-test")
    register_remote_board(app)

    class FakePort:
        device = "COM20"
        name = "COM20"

    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [FakePort()])

    class FakeSerial:
        def __init__(self, *args, **kwargs):
            pass

        def close(self):
            pass

    monkeypatch.setattr("serial.Serial", FakeSerial)
    result = await app.call_tool("serial_status", {"port": "COM20"})
    payload = result.structured_content
    assert payload["port"] == "COM20"
    assert payload["exists"] is True
    assert payload["in_use"] is False
    assert payload["error"] == ""


@pytest.mark.asyncio
async def test_serial_status_detects_busy_port(monkeypatch):
    """serial_status surfaces a busy port without crashing."""
    from fastmcp import FastMCP
    from mcp_tools.tools.remote_board import register as register_remote_board

    app = FastMCP("serial-status-busy")
    register_remote_board(app)

    class FakePort:
        device = "COM21"
        name = "COM21"

    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [FakePort()])

    def _fail(*args, **kwargs):
        raise PermissionError("Access denied")

    monkeypatch.setattr("serial.Serial", _fail)
    result = await app.call_tool("serial_status", {"port": "COM21"})
    payload = result.structured_content
    assert payload["exists"] is True
    assert payload["in_use"] is True
    assert "Access denied" in payload["error"]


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
