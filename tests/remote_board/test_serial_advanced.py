"""Advanced serial tests — edge cases."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from mcp_tools.tools.remote_board.protocol import ConnectionConfig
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


# ---------- execute(): echo stripping ----------

_PROMPT = b"root@OpenWrt:~# "


def _conn_with_reply(reply: bytes) -> SerialConnection:
    """A connection whose next _expect_raw returns *reply* + the prompt match.

    Mirrors the real call shape: ``consumed`` spans up to and including the
    prompt, and ``matched`` is the prompt text itself.
    """
    c = SerialConnection()
    c._ser = MagicMock()
    c._ser.is_open = True
    c._config = ConnectionConfig(protocol="serial", host="COM20")
    c._expect_raw = MagicMock(  # type: ignore[method-assign]
        return_value=(reply + _PROMPT, _PROMPT)
    )
    return c


def test_execute_strips_exact_echo():
    """The echoed command is removed from the output."""
    c = _conn_with_reply(b"echo hi\r\nhi\r\n")
    result = c._execute_sync("echo hi", timeout=1.0)
    assert result.output == "hi"


def test_execute_strips_echo_with_leading_prompt_space():
    """A stray leading space (late prompt whitespace) must not defeat stripping.

    At 9600 baud the prompt's trailing space sometimes arrives after the
    prompt match and lands in front of the next echo, yielding
    ``b' echo hi\\r\\n...'``.  Regression guard for that real-hardware race.
    """
    c = _conn_with_reply(b" echo hi\r\nhi\r\n")
    result = c._execute_sync("echo hi", timeout=1.0)
    assert result.output == "hi"


def test_execute_keeps_real_output_that_looks_like_echo():
    """A first line that merely resembles the command is not over-stripped."""
    c = _conn_with_reply(b"hello world\r\n")
    result = c._execute_sync("echo hi", timeout=1.0)
    assert "hello world" in result.output
