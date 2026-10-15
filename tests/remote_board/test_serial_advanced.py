"""Advanced serial tests — edge cases."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from mcp_tools.tools.remote_board.serial import SerialConnection


@pytest.mark.asyncio
async def test_send_bytes():
    """send writes raw bytes to the serial port."""
    c = SerialConnection()
    c._ser = MagicMock()
    c._ser.is_open = True

    await c.send(b"test data")
    c._ser.write.assert_called_once_with(b"test data")


@pytest.mark.asyncio
async def test_send_not_connected():
    """send raises RuntimeError when not connected."""
    c = SerialConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.send(b"data")


@pytest.mark.asyncio
async def test_recv_collects_data():
    """recv reads the reader-thread buffer (take-and-clear)."""
    c = SerialConnection()
    c._ser = MagicMock()
    c._ser.is_open = True
    c._rx_buffer.extend(b"hello")

    data = await c.recv(timeout=0.5)
    assert data == b"hello"


@pytest.mark.asyncio
async def test_recv_not_connected():
    """recv raises RuntimeError when not connected."""
    c = SerialConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.recv(timeout=1.0)


@pytest.mark.asyncio
async def test_disconnect_not_connected():
    """disconnect is safe when not connected."""
    c = SerialConnection()
    await c.disconnect()


@pytest.mark.asyncio
async def test_disconnect_closes_serial():
    """disconnect closes the serial port."""
    c = SerialConnection()
    c._ser = MagicMock()
    c._ser.is_open = True
    ser_ref = c._ser

    await c.disconnect()
    ser_ref.close.assert_called_once()
    assert c._ser is None


@pytest.mark.asyncio
async def test_upload_not_connected():
    """upload raises RuntimeError when not connected."""
    c = SerialConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.upload("/local", "/remote")


@pytest.mark.asyncio
async def test_download_not_connected():
    """download raises RuntimeError when not connected."""
    c = SerialConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.download("/remote", "/local")
