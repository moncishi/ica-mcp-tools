"""Tests for SSH connection — execute, SFTP, per-connection lock."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ExecuteResult,
    TransferResult,
)
from mcp_tools.tools.remote_board.ssh import SSHConnection


@pytest.fixture
def mock_client() -> MagicMock:
    client = MagicMock()
    transport = MagicMock()
    client.get_transport.return_value = transport
    return client


@pytest.fixture
def mock_sftp() -> MagicMock:
    return MagicMock()


@pytest.fixture
def conn(mock_client, mock_sftp) -> SSHConnection:
    c = SSHConnection()
    c._client = mock_client
    c._sftp = mock_sftp
    return c


@pytest.mark.asyncio
async def test_connect(conn, mock_client):
    """SSH connect opens client and SFTP."""
    mock_client.open_sftp = MagicMock(return_value=MagicMock())

    config = ConnectionConfig(
        protocol="ssh",
        host="192.168.1.1",
        port=22,
        username="root",
        password="admin",
        timeout=30.0,
    )

    with patch("asyncio.to_thread", new_callable=AsyncMock) as mock_thread:
        mock_thread.side_effect = [mock_client, mock_client.open_sftp()]
        await conn.connect(config)

    assert conn._client is not None
    assert conn._sftp is not None


@pytest.mark.asyncio
async def test_execute_success(conn, mock_client):
    """execute returns command output with exit code."""
    stdout = MagicMock()
    stdout.channel.recv_exit_status.return_value = 0
    stdout.read.return_value = b"hello world\n"
    stderr = MagicMock()
    stderr.read.return_value = b""
    mock_client.exec_command = MagicMock(return_value=(MagicMock(), stdout, stderr))

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with patch("asyncio.to_thread", side_effect=_to_thread):
        result = await conn.execute("echo hello", timeout=10.0)

    assert isinstance(result, ExecuteResult)
    assert "hello world" in result.output
    assert result.exit_code == 0


@pytest.mark.asyncio
async def test_execute_with_stderr(conn, mock_client):
    """execute includes stderr in output."""
    stdout = MagicMock()
    stdout.channel.recv_exit_status.return_value = 1
    stdout.read.return_value = b""
    stderr = MagicMock()
    stderr.read.return_value = b"error msg"
    mock_client.exec_command = MagicMock(return_value=(MagicMock(), stdout, stderr))

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with patch("asyncio.to_thread", side_effect=_to_thread):
        result = await conn.execute("bad-cmd", timeout=10.0)

    assert "[stderr]" in result.output
    assert "error msg" in result.output


@pytest.mark.asyncio
async def test_sftp_upload(conn, mock_sftp, tmp_path):
    """SFTP upload transfers file and reports size."""
    local = tmp_path / "test.txt"
    local.write_text("hello")

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with (
        patch("asyncio.to_thread", side_effect=_to_thread),
        patch("os.path.getsize", return_value=5),
    ):
        result = await conn.upload(str(local), "/remote/test.txt")

    assert isinstance(result, TransferResult)
    assert result.bytes_transferred == 5
    mock_sftp.put.assert_called_once()


@pytest.mark.asyncio
async def test_sftp_download(conn, mock_sftp, tmp_path):
    """SFTP download transfers file and reports size."""
    local = tmp_path / "downloaded.txt"
    mock_sftp.get = MagicMock()

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with (
        patch("asyncio.to_thread", side_effect=_to_thread),
        patch("os.path.getsize", return_value=1024),
    ):
        result = await conn.download("/remote/file.bin", str(local))

    assert isinstance(result, TransferResult)
    assert result.bytes_transferred == 1024
    mock_sftp.get.assert_called_once()


@pytest.mark.asyncio
async def test_per_connection_lock(conn):
    """Lock exists and is an asyncio.Lock."""
    assert hasattr(conn, "_lock")
    import asyncio

    assert isinstance(conn._lock, asyncio.Lock)


@pytest.mark.asyncio
async def test_execute_not_connected():
    """execute without connect raises RuntimeError."""
    conn = SSHConnection()
    with pytest.raises(RuntimeError, match="not connected"):
        await conn.execute("ls", timeout=10.0)
