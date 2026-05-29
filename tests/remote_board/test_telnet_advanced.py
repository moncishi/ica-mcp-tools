"""Advanced Telnet tests — edge cases, error handling."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_tools.tools.remote_board.protocol import ConnectionConfig
from mcp_tools.tools.remote_board.telnet import TelnetConnection


@pytest.mark.asyncio
async def test_disconnect_not_connected():
    """disconnect is safe when not connected."""
    c = TelnetConnection()
    await c.disconnect()


@pytest.mark.asyncio
async def test_disconnect_closes_writer():
    """disconnect closes the telnet writer."""
    c = TelnetConnection()
    c._reader = AsyncMock()
    c._writer = MagicMock()
    writer_ref = c._writer

    await c.disconnect()
    writer_ref.close.assert_called_once()
    assert c._writer is None


@pytest.mark.asyncio
async def test_connect_failure():
    """connect propagates telnet connection errors."""
    c = TelnetConnection()

    with patch("telnetlib3.open_connection", new_callable=AsyncMock) as mock_open:
        mock_open.side_effect = ConnectionError("connection refused")

        with pytest.raises(ConnectionError):
            await c.connect(
                ConnectionConfig(protocol="telnet", host="10.0.0.1", port=23)
            )


@pytest.mark.asyncio
async def test_execute_timeout():
    """execute with timeout returns partial data."""
    c = TelnetConnection()
    c._reader = AsyncMock()
    c._writer = MagicMock()
    c._config = ConnectionConfig(protocol="telnet", host="10.0.0.1", port=23)
    c._reader.read.return_value = "partial\noutput\n"

    result = await c.execute("slow-cmd", timeout=0.2)
    assert result.timed_out
    assert "partial" in result.output


@pytest.mark.asyncio
async def test_upload_not_connected():
    """upload raises RuntimeError when not connected."""
    c = TelnetConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.upload("/local", "/remote")


@pytest.mark.asyncio
async def test_download_not_connected():
    """download raises RuntimeError when not connected."""
    c = TelnetConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.download("/remote", "/local")
