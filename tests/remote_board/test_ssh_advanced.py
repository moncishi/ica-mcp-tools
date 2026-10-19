"""Advanced SSH tests — edge cases, error handling."""

from __future__ import annotations

import socket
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
async def test_connect_without_sftp_enables_scp_fallback():
    """SSH remains connected when the SFTP subsystem is unavailable."""
    c = SSHConnection()
    client = MagicMock()
    config = ConnectionConfig(
        protocol="ssh", host="192.168.1.1", port=22,
        username="root", password="admin",
    )

    with patch("asyncio.to_thread", new_callable=AsyncMock) as mock_thread:
        mock_thread.side_effect = [client, RuntimeError("subsystem unavailable")]
        await c.connect(config)

    assert c._client is client
    assert c._sftp is None


@pytest.mark.asyncio
async def test_scp_upload_failure_has_protocol_context():
    c = SSHConnection()
    c._client = MagicMock()
    scp = MagicMock()
    scp.put.side_effect = RuntimeError("remote scp failed")
    scp_client = MagicMock()
    scp_client.return_value.__enter__.return_value = scp

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with (
        patch("asyncio.to_thread", side_effect=_to_thread),
        patch("mcp_tools.tools.remote_board.ssh.SCPClient", scp_client),
        pytest.raises(RuntimeError, match="SCP upload failed: remote scp failed"),
    ):
        await c.upload("/local", "/remote")


@pytest.mark.asyncio
async def test_execute_timeout(conn):
    """A socket timeout is reported as timed_out."""
    conn._client.exec_command = MagicMock(side_effect=socket.timeout("timed out"))

    with patch("asyncio.to_thread", side_effect=lambda fn, *a, **kw: fn()):
        result = await conn.execute("slow-cmd", timeout=1.0)

    assert result.timed_out
    assert result.exit_code == -1


@pytest.mark.asyncio
async def test_execute_error_is_not_reported_as_timeout(conn):
    """A non-timeout failure must not masquerade as a timeout."""
    conn._client.exec_command = MagicMock(side_effect=RuntimeError("channel closed"))

    with patch("asyncio.to_thread", side_effect=lambda fn, *a, **kw: fn()):
        result = await conn.execute("bad-cmd", timeout=1.0)

    assert not result.timed_out
    assert result.exit_code == -1
    assert "channel closed" in result.output
