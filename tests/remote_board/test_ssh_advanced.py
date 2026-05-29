"""Advanced SSH tests — edge cases, error handling."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_tools.tools.remote_board.protocol import ConnectionConfig
from mcp_tools.tools.remote_board.ssh import SSHConnection


@pytest.fixture
def conn() -> SSHConnection:
    c = SSHConnection()
    c._client = MagicMock()
    c._sftp = MagicMock()
    return c


@pytest.mark.asyncio
async def test_disconnect_not_connected():
    """disconnect is safe when not connected."""
    c = SSHConnection()
    await c.disconnect()


@pytest.mark.asyncio
async def test_disconnect_closes_sftp_and_client(conn):
    """disconnect closes SFTP and client."""
    sftp_ref = conn._sftp
    client_ref = conn._client

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with patch("asyncio.to_thread", side_effect=_to_thread):
        await conn.disconnect()

    sftp_ref.close.assert_called_once()
    client_ref.close.assert_called_once()
    assert conn._sftp is None
    assert conn._client is None


@pytest.mark.asyncio
async def test_disconnect_handles_sftp_close_error(conn):
    """disconnect continues even if SFTP close fails."""
    conn._sftp.close.side_effect = RuntimeError("sftp error")
    client_ref = conn._client

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with patch("asyncio.to_thread", side_effect=_to_thread):
        await conn.disconnect()

    client_ref.close.assert_called_once()


@pytest.mark.asyncio
async def test_upload_not_connected():
    """upload raises RuntimeError when not connected."""
    c = SSHConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.upload("/local", "/remote")


@pytest.mark.asyncio
async def test_download_not_connected():
    """download raises RuntimeError when not connected."""
    c = SSHConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await c.download("/remote", "/local")


@pytest.mark.asyncio
async def test_connect_handles_failure():
    """connect raises when paramiko fails."""
    c = SSHConnection()

    async def _to_thread(fn, *args, **kwargs):
        raise RuntimeError("connection refused")

    config = ConnectionConfig(
        protocol="ssh", host="192.168.1.1", port=22,
        username="root", password="wrong",
    )

    with patch("asyncio.to_thread", side_effect=_to_thread):
        with pytest.raises(RuntimeError, match="connection refused"):
            await c.connect(config)


@pytest.mark.asyncio
async def test_execute_timeout(conn):
    """execute handles timeout/error gracefully."""
    conn._client.exec_command = MagicMock(side_effect=RuntimeError("timeout"))

    def _exec():
        raise RuntimeError("timeout")

    with patch("asyncio.to_thread", side_effect=lambda fn, *a, **kw: _exec()):
        result = await conn.execute("bad-cmd", timeout=1.0)

    assert result.timed_out
