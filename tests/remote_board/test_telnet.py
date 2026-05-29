"""Tests for Telnet connection — prompt matching, timeout."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_tools.tools.remote_board.protocol import ConnectionConfig, ExecuteResult
from mcp_tools.tools.remote_board.telnet import TelnetConnection


@pytest.fixture
def mock_streams() -> tuple[AsyncMock, AsyncMock]:
    reader = AsyncMock()
    writer = MagicMock()
    return reader, writer


@pytest.fixture
def conn(mock_streams) -> TelnetConnection:
    reader, writer = mock_streams
    c = TelnetConnection()
    c._reader = reader
    c._writer = writer
    c._config = ConnectionConfig(protocol="telnet", host="192.168.1.100", port=23)
    return c


@pytest.mark.asyncio
async def test_execute_matched(conn, mock_streams):
    """execute returns output when prompt is matched."""
    reader, writer = mock_streams
    reader.read.side_effect = [
        "welcome\n",
        "board# ",
        "",
    ]

    result = await conn.execute("show version", timeout=10.0)
    assert isinstance(result, ExecuteResult)
    assert not result.timed_out
    assert "welcome" in result.output


@pytest.mark.asyncio
async def test_execute_timeout(conn, mock_streams):
    """Timeout returns partial data with timed_out=True."""
    reader, writer = mock_streams
    reader.read.return_value = "partial data\n"

    result = await conn.execute("slow-cmd", timeout=0.5)
    assert result.timed_out is True
    assert "partial data" in result.output


@pytest.mark.asyncio
async def test_execute_not_connected():
    """execute without connect raises RuntimeError."""
    conn = TelnetConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await conn.execute("ls", timeout=10.0)


@pytest.mark.asyncio
async def test_connection_lifecycle():
    """connect and disconnect lifecycle."""
    conn = TelnetConnection()
    mock_reader = AsyncMock()
    mock_writer = MagicMock()

    with patch("telnetlib3.open_connection", new_callable=AsyncMock) as mock_open:
        mock_open.return_value = (mock_reader, mock_writer)
        await conn.connect(
            ConnectionConfig(protocol="telnet", host="10.0.0.1", port=23, timeout=30.0)
        )
        assert conn._reader is not None
        assert conn._writer is not None

    await conn.disconnect()
    assert conn._writer is None


@pytest.mark.asyncio
async def test_lock_exists(conn):
    """Connection has an asyncio.Lock."""
    import asyncio

    assert isinstance(conn._lock, asyncio.Lock)
