"""Tests for chunked base64 file transfer."""

from __future__ import annotations

import base64
from unittest.mock import AsyncMock

import pytest

from mcp_tools.tools.remote_board.file_transfer import download_base64, upload_base64
from mcp_tools.tools.remote_board.protocol import ExecuteResult


@pytest.fixture
def mock_transport():
    transport = AsyncMock()

    async def fake_execute(cmd, timeout):
        return ExecuteResult(output="ok\n")

    transport.execute = fake_execute
    return transport


@pytest.mark.asyncio
async def test_upload_base64_small_file(mock_transport, tmp_path):
    """Small file upload produces correct base64 chunks."""
    local = tmp_path / "test.txt"
    local.write_text("hello world")

    result = await upload_base64(mock_transport, str(local), "/remote/test.txt")
    assert result.bytes_transferred > 0
    assert result.duration_ms >= 0


@pytest.mark.asyncio
async def test_upload_base64_binary(mock_transport, tmp_path):
    """Binary file upload works."""
    local = tmp_path / "data.bin"
    local.write_bytes(bytes(range(256)))

    result = await upload_base64(mock_transport, str(local), "/remote/data.bin")
    assert result.bytes_transferred == 256
    assert result.duration_ms >= 0


@pytest.mark.asyncio
async def test_download_base64(mock_transport, tmp_path):
    """Base64 download decodes correctly."""
    content = b"remote file content"
    b64 = base64.b64encode(content).decode("ascii")

    call_count = 0

    async def fake_execute(cmd, timeout):
        nonlocal call_count
        if "base64 " in cmd and ">" in cmd:
            return ExecuteResult(output=f"{len(b64)}\n")
        elif "dd if=" in cmd:
            call_count += 1
            if call_count == 1:
                return ExecuteResult(output=b64)
            return ExecuteResult(output="")
        elif "rm " in cmd:
            return ExecuteResult(output="")
        return ExecuteResult(output="")

    mock_transport.execute = fake_execute
    local = tmp_path / "downloaded.bin"

    result = await download_base64(mock_transport, "/remote/file.bin", str(local))
    assert result.bytes_transferred == len(content)
    assert local.read_bytes() == content


@pytest.mark.asyncio
async def test_upload_empty_file(mock_transport, tmp_path):
    """Empty file upload produces empty base64."""
    local = tmp_path / "empty.txt"
    local.write_text("")

    result = await upload_base64(mock_transport, str(local), "/remote/empty.txt")
    assert result.bytes_transferred == 0


@pytest.mark.asyncio
async def test_upload_detects_remote_truncation(tmp_path):
    """A short remote temp file is reported as an error, not success."""
    transport = AsyncMock()
    calls: list[str] = []

    async def fake_execute(cmd, timeout):
        calls.append(cmd)
        if "wc -c" in cmd:
            return ExecuteResult(output="5\n")  # far fewer than the b64 length
        return ExecuteResult(output="")

    transport.execute = fake_execute
    local = tmp_path / "fw.bin"
    local.write_bytes(b"x" * 100)

    with pytest.raises(RuntimeError, match="truncated"):
        await upload_base64(transport, str(local), "/remote/fw.bin")

    # The temp file must still be cleaned up despite the failure.
    assert any(c.startswith("rm ") for c in calls)


@pytest.mark.asyncio
async def test_upload_cleans_temp_on_decode_failure(tmp_path):
    """A failure in the decode step still removes the remote temp file."""
    transport = AsyncMock()
    calls: list[str] = []

    async def fake_execute(cmd, timeout):
        calls.append(cmd)
        if cmd.startswith("base64 -d"):
            raise RuntimeError("decode failed")
        return ExecuteResult(output="")

    transport.execute = fake_execute
    local = tmp_path / "fw.bin"
    local.write_bytes(b"x" * 100)

    with pytest.raises(RuntimeError, match="decode failed"):
        await upload_base64(transport, str(local), "/remote/fw.bin")

    assert any(c.startswith("rm ") for c in calls)
