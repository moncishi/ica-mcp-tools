"""Tests for SSH connection — execute, SFTP, per-connection lock."""

from __future__ import annotations

import time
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


class _HungChannel:
    """Channel whose command never exits: exit_status_ready() is always False.

    ``recv_exit_status`` must never be reached on this fake — the timeout
    path has to close the channel and return partial output instead.
    """

    def __init__(self, out: bytes = b"", err: bytes = b""):
        self._out = bytearray(out)
        self._err = bytearray(err)
        self.close_called = False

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
        return False

    def close(self) -> None:
        self.close_called = True

    def recv_exit_status(self) -> int:
        raise AssertionError("recv_exit_status() must not be called on timeout")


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
async def test_execute_timeout_returns_partial_output(conn, mock_client):
    """A command that never exits returns within a bounded time, keeping output.

    Regression guard for the timeout bug: the old code called
    ``recv_exit_status()`` unconditionally after the deadline, which blocks
    forever when the process never exits.
    """
    chan = _HungChannel(out=b"partial stdout\n", err=b"partial stderr")
    stdout = MagicMock()
    stdout.channel = chan
    stderr = MagicMock()
    mock_client.exec_command = MagicMock(return_value=(MagicMock(), stdout, stderr))

    async def _to_thread(fn, *args, **kwargs):
        return fn()

    with patch("asyncio.to_thread", side_effect=_to_thread):
        start = time.monotonic()
        result = await conn.execute("sleep 100", timeout=0.02)
        elapsed = time.monotonic() - start

    assert elapsed < 2.0
    assert result.timed_out is True
    assert result.exit_code == -1
    assert "partial stdout" in result.output
    assert "[stderr]" in result.output
    assert "partial stderr" in result.output
    assert chan.close_called is True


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


@pytest.mark.asyncio
async def test_runtime_sftp_failure_falls_back_to_scp(mock_client, mock_sftp, tmp_path):
    """Runtime SFTP failure closes SFTP and transparently retries over SCP."""
    conn = SSHConnection()
    conn._client = mock_client
    conn._sftp = mock_sftp
    mock_sftp.put.side_effect = RuntimeError("sftp subsystem died mid-transfer")
    mock_sftp.get.side_effect = RuntimeError("sftp subsystem died mid-download")

    scp = MagicMock()
    scp_client = MagicMock()
    scp_client.return_value.__enter__.return_value = scp

    local_up = tmp_path / "fw.bin"
    local_up.write_bytes(b"PAYLOAD")
    local_down = tmp_path / "out.bin"

    async def _to_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    with (
        patch("asyncio.to_thread", side_effect=_to_thread),
        patch("mcp_tools.tools.remote_board.ssh.SCPClient", scp_client),
        patch("os.path.getsize", return_value=7),
    ):
        up_res = await conn.upload(str(local_up), "/tmp/fw.bin")
        assert up_res.bytes_transferred == 7
        assert conn._sftp is None
        scp.put.assert_called_once_with(str(local_up), remote_path="/tmp/fw.bin")

        conn._sftp = mock_sftp
        down_res = await conn.download("/tmp/out.bin", str(local_down))
        assert down_res.bytes_transferred == 7
        assert conn._sftp is None
        scp.get.assert_called_once_with("/tmp/out.bin", local_path=str(local_down))


@pytest.mark.asyncio
async def test_persistent_shell_preserves_context_and_captures_exit_code():
    """invoke_shell persistent session extracts clean output and exit_code."""
    conn = SSHConnection()
    client = MagicMock()
    conn._client = client

    out_buf = bytearray(b"Welcome to DUT\r\nroot@dut:~# ")

    class FakeShellChannel:
        closed = False

        def recv_ready(self):
            return bool(out_buf)

        def recv(self, n):
            chunk = bytes(out_buf[:n])
            del out_buf[:n]
            return chunk

        def recv_stderr_ready(self):
            return False

        def sendall(self, data: bytes):
            text = data.decode("utf-8")
            out_buf.extend(data)
            for line in text.splitlines():
                if line.startswith('echo "__ICA_DONE_'):
                    marker = line.split('"')[1].split(":")[0]
                    out_buf.extend(f"ok-from-tmp\r\n{marker}:0\r\n".encode())

        def close(self):
            self.closed = True

    client.invoke_shell.return_value = FakeShellChannel()

    opened = await conn.shell_open(wait_s=0.3)
    assert opened["open"] is True
    assert "Welcome to DUT" in opened["banner"]

    res = await conn.shell_exec("cd /tmp && pwd", timeout_s=2.0)
    assert res["exit_code"] == 0
    assert res["timed_out"] is False
    assert "ok-from-tmp" in res["output"]

    await conn.shell_close()
    assert conn._shell is None


@pytest.mark.asyncio
async def test_ssh_tools_staging_dir_boundary_and_cleanup(monkeypatch, tmp_path):
    """ssh_upload/download enforce staging_dir; disconnect/dead exec clean registry."""
    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError
    from mcp_tools.config import AppConfig
    from mcp_tools.tools.remote_board import register as register_rb
    from mcp_tools.tools.remote_board.protocol import get_connection, save_connection

    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.get_config",
        lambda: AppConfig(staging_dir=str(tmp_path)),
    )

    app = FastMCP("ssh-boundary-test")
    register_rb(app)

    conn = MagicMock(spec=SSHConnection)
    conn.connection_lost = False
    conn.is_transport_dead.return_value = False
    conn.upload = AsyncMock(return_value=TransferResult(bytes_transferred=3, duration_ms=1.0))
    conn.download = AsyncMock(return_value=TransferResult(bytes_transferred=4, duration_ms=1.0))
    save_connection("ssh://10.0.0.2:22", conn)

    # Traversal rejected on upload & download
    with pytest.raises(ToolError, match="escapes staging_dir"):
        await app.call_tool(
            "ssh_upload",
            {"connection_id": "ssh://10.0.0.2:22", "local_path": "../secret", "remote_path": "/tmp/a"},
        )
    with pytest.raises(ToolError, match="escapes staging_dir"):
        await app.call_tool(
            "ssh_download",
            {"connection_id": "ssh://10.0.0.2:22", "remote_path": "/tmp/a", "local_path": "/outside/b"},
        )

    # Exact subpath created and passed to download
    await app.call_tool(
        "ssh_download",
        {"connection_id": "ssh://10.0.0.2:22", "remote_path": "/tmp/a", "local_path": "sub/exact.bin"},
    )
    assert (tmp_path / "sub").is_dir()
    conn.download.assert_awaited_once_with(
        "/tmp/a", str((tmp_path / "sub" / "exact.bin").resolve())
    )

    # Dead transport removes zombie entry and raises ToolError
    conn.is_transport_dead.return_value = True
    with pytest.raises(ToolError, match="connection lost"):
        await app.call_tool(
            "ssh_execute", {"connection_id": "ssh://10.0.0.2:22", "command": "ls"}
        )
    assert get_connection("ssh://10.0.0.2:22") is None

    # ssh_disconnect still removes registry even if conn.disconnect() raises
    bad_conn = MagicMock(spec=SSHConnection)
    bad_conn.disconnect = AsyncMock(side_effect=RuntimeError("socket reset"))
    save_connection("ssh://10.0.0.3:22", bad_conn)
    with pytest.raises(ToolError, match="Disconnect failed"):
        await app.call_tool("ssh_disconnect", {"connection_id": "ssh://10.0.0.3:22"})
    assert get_connection("ssh://10.0.0.3:22") is None


class TestPasswordlessAuth:
    """Passwordless SSH (username-only, e.g. OpenWrt/Dropbear root without password)."""

    def test_auth_none_succeeds_first(self):
        from mcp_tools.tools.remote_board.ssh import _authenticate_transport

        transport = MagicMock()
        transport.is_authenticated.return_value = True
        cfg = ConnectionConfig(protocol="ssh", host="192.168.1.1", username="root", password="")

        _authenticate_transport(transport, cfg)

        transport.auth_none.assert_called_once_with("root")
        transport.auth_password.assert_not_called()
        transport.auth_interactive.assert_not_called()

    def test_fallback_to_empty_password_when_auth_none_rejected(self):
        import paramiko
        from mcp_tools.tools.remote_board.ssh import _authenticate_transport

        transport = MagicMock()
        transport.auth_none.side_effect = paramiko.BadAuthenticationType("rejected", ["password"])
        transport.is_authenticated.return_value = True
        cfg = ConnectionConfig(protocol="ssh", host="192.168.1.1", username="root", password="")

        _authenticate_transport(transport, cfg)

        transport.auth_none.assert_called_once_with("root")
        transport.auth_password.assert_called_once_with("root", "")
        transport.auth_interactive.assert_not_called()

    def test_fallback_to_keyboard_interactive_when_none_and_empty_password_rejected(self):
        import paramiko
        from mcp_tools.tools.remote_board.ssh import _authenticate_transport

        transport = MagicMock()
        transport.auth_none.side_effect = paramiko.AuthenticationException("no none")
        transport.auth_password.side_effect = paramiko.AuthenticationException("no password")
        transport.is_authenticated.return_value = True
        cfg = ConnectionConfig(protocol="ssh", host="192.168.1.1", username="root", password="")

        _authenticate_transport(transport, cfg)

        transport.auth_none.assert_called_once_with("root")
        transport.auth_password.assert_called_once_with("root", "")
        transport.auth_interactive.assert_called_once()
        # Verify handler returns empty strings matching prompt count
        handler = transport.auth_interactive.call_args[0][1]
        assert handler("", "", [("Password:", False)]) == [""]

    def test_all_passwordless_methods_fail_raises(self):
        import paramiko
        from mcp_tools.tools.remote_board.ssh import _authenticate_transport

        transport = MagicMock()
        transport.auth_none.side_effect = paramiko.AuthenticationException("no none")
        transport.auth_password.side_effect = paramiko.AuthenticationException("no empty pw")
        transport.auth_interactive.side_effect = paramiko.AuthenticationException("no kbd")
        cfg = ConnectionConfig(protocol="ssh", host="192.168.1.1", username="root", password="")

        with pytest.raises(paramiko.AuthenticationException, match="no kbd"):
            _authenticate_transport(transport, cfg)

    def test_non_empty_password_uses_password_auth_directly(self):
        from mcp_tools.tools.remote_board.ssh import _authenticate_transport

        transport = MagicMock()
        cfg = ConnectionConfig(protocol="ssh", host="192.168.1.1", username="root", password="secret")

        _authenticate_transport(transport, cfg)

        transport.auth_password.assert_called_once_with("root", "secret")
        transport.auth_none.assert_not_called()
