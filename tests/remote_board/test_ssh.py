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


class _FakeChannel:
    """Minimal paramiko channel stand-in for execute().

    ``recv_exit_status`` refuses to answer until both buffers are drained,
    which mirrors the real hazard: asking for the exit status before the
    channel window is drained deadlocks.  A test that regresses to the old
    order therefore fails loudly instead of hanging the suite.
    """

    def __init__(self, out: bytes = b"", err: bytes = b"", exit_code: int = 0):
        self._out = bytearray(out)
        self._err = bytearray(err)
        self._exit_code = exit_code

    def recv_ready(self) -> bool:
        return bool(self._out)

    def recv(self, n: int) -> bytes:
        chunk = bytes(self._out[:n])
        del self._out[:n]
        return chunk

    def recv_stderr_ready(self) -> bool:
        return bool(self._err)

    def recv_stderr(self, n: int) -> bytes:
        chunk = bytes(self._err[:n])
        del self._err[:n]
        return chunk

    def exit_status_ready(self) -> bool:
        return True

    def recv_exit_status(self) -> int:
        if self._out or self._err:
            raise AssertionError("recv_exit_status() called before draining")
        return self._exit_code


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
    chan = _FakeChannel(out=b"hello world\n")
    stdout = MagicMock()
    stdout.channel = chan
    stderr = MagicMock()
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
    chan = _FakeChannel(err=b"error msg", exit_code=1)
    stdout = MagicMock()
    stdout.channel = chan
    stderr = MagicMock()
    mock_client.exec_command = MagicMock(return_value=(MagicMock(), stdout, stderr))

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with patch("asyncio.to_thread", side_effect=_to_thread):
        result = await conn.execute("bad-cmd", timeout=10.0)

    assert "[stderr]" in result.output
    assert "error msg" in result.output


@pytest.mark.asyncio
async def test_execute_large_output_does_not_deadlock(conn, mock_client):
    """Output larger than a channel window must still complete.

    Regression guard for the recv_exit_status-before-read deadlock: the fake
    channel refuses to report an exit status until fully drained, so the old
    call order would raise here.
    """
    payload = b"x" * (256 * 1024)  # far beyond a typical window
    chan = _FakeChannel(out=payload)
    stdout = MagicMock()
    stdout.channel = chan
    stderr = MagicMock()
    mock_client.exec_command = MagicMock(return_value=(MagicMock(), stdout, stderr))

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with patch("asyncio.to_thread", side_effect=_to_thread):
        result = await conn.execute("cat bigfile", timeout=10.0)

    assert result.exit_code == 0
    assert len(result.output) == len(payload)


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
async def test_scp_upload_fallback(mock_client, tmp_path):
    """Upload uses traditional SCP when SFTP is unavailable."""
    conn = SSHConnection()
    conn._client = mock_client
    scp = MagicMock()
    scp_client = MagicMock()
    scp_client.return_value.__enter__.return_value = scp
    local = tmp_path / "test.txt"
    local.write_text("hello")

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with (
        patch("asyncio.to_thread", side_effect=_to_thread),
        patch("mcp_tools.tools.remote_board.ssh.SCPClient", scp_client),
    ):
        result = await conn.upload(str(local), "/remote/test.txt")

    assert result.bytes_transferred == 5
    scp_client.assert_called_once_with(
        mock_client.get_transport.return_value, socket_timeout=30.0
    )
    scp.put.assert_called_once_with(
        str(local), remote_path="/remote/test.txt"
    )


@pytest.mark.asyncio
async def test_scp_download_fallback(mock_client, tmp_path):
    """Download uses traditional SCP when SFTP is unavailable."""
    conn = SSHConnection()
    conn._client = mock_client
    scp = MagicMock()
    scp_client = MagicMock()
    scp_client.return_value.__enter__.return_value = scp
    local = tmp_path / "downloaded.txt"

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with (
        patch("asyncio.to_thread", side_effect=_to_thread),
        patch("mcp_tools.tools.remote_board.ssh.SCPClient", scp_client),
        patch("os.path.getsize", return_value=1024),
    ):
        result = await conn.download("/remote/file.bin", str(local))

    assert result.bytes_transferred == 1024
    scp_client.assert_called_once_with(
        mock_client.get_transport.return_value, socket_timeout=30.0
    )
    scp.get.assert_called_once_with(
        "/remote/file.bin", local_path=str(local)
    )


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
